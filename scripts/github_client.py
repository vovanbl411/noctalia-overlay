"""GitHub REST client retained for the existing publication workflow."""

from __future__ import annotations

import http.client
import json
import re
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

API_VERSION = "2022-11-28"
SEARCH_API_URL = "https://api.github.com/search/issues"
PULLS_API_URL = "https://api.github.com/repos/{repository}/pulls"
GIT_SHA_PATTERN = re.compile(r"^[0-9a-f]{40}$")


class WatcherError(RuntimeError):
    """Raised for invalid input or a GitHub API failure."""


class NoRedirect(HTTPRedirectHandler):
    """Keep authenticated API requests on their exact endpoint."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class GitHubClient:
    """Small GitHub REST client for release discovery and Draft PR publication."""

    def __init__(self, token: str, repository: str) -> None:
        self._token = token
        self._repository = repository

    def has_open_pull_request_matching_title(self, title: str) -> bool:
        query = f'repo:{self._repository} is:pr is:open in:title "{title}"'
        payload = self._request_json(
            f"{SEARCH_API_URL}?{urlencode({'q': query, 'per_page': 1})}"
        )
        total_count = payload.get("total_count")
        items = payload.get("items")
        if (
            payload.get("incomplete_results") is not False
            or type(total_count) is not int
            or total_count < 0
            or not isinstance(items, list)
            or len(items) != min(total_count, 1)
            or any(
                not isinstance(item, dict)
                or item.get("state") != "open"
                or not isinstance(item.get("pull_request"), dict)
                for item in items
            )
        ):
            raise WatcherError("GitHub pull request search response is incomplete or malformed.")
        return total_count > 0

    def pull_requests_for_head(self, branch: str, *, state: str = "all") -> list[dict]:
        """Check an exact same-repository head, including closed PRs when requested."""
        owner = self._repository.split("/", maxsplit=1)[0]
        pulls = self._request_list(
            PULLS_API_URL.format(repository=self._repository),
            query={"state": state, "head": f"{owner}:{branch}", "per_page": "100"},
        )
        # A full page is inconclusive. The caller must not infer absence from it
        # or use it to confirm the outcome of a write.
        if len(pulls) >= 100 or any(
            not self._valid_pull_request(pull, branch)
            or (state == "open" and pull["state"] != "open")
            for pull in pulls
        ):
            raise WatcherError("GitHub exact-head pull request response is inconclusive.")
        return pulls

    def _valid_pull_request(self, pull: object, branch: str) -> bool:
        if not isinstance(pull, dict):
            return False
        head, base = pull.get("head"), pull.get("base")
        number = pull.get("number")
        if (
            type(number) is not int
            or number <= 0
            or pull.get("html_url") != f"https://github.com/{self._repository}/pull/{number}"
            or pull.get("state") not in ("open", "closed")
            or type(pull.get("draft")) is not bool
        ):
            return False
        for side in (head, base):
            if not isinstance(side, dict) or not isinstance(side.get("repo"), dict):
                return False
            if side["repo"].get("full_name") != self._repository:
                return False
        return (
            head.get("ref") == branch
            and isinstance(head.get("sha"), str)
            and GIT_SHA_PATTERN.fullmatch(head["sha"]) is not None
            and isinstance(base.get("ref"), str)
            and bool(base["ref"])
        )

    def create_draft(
        self, title: str, branch: str, body: str, commit: str, base: str
    ) -> str:
        payload = self._request_json(
            PULLS_API_URL.format(repository=self._repository),
            data={"title": title, "body": body, "head": branch, "base": "main", "draft": True},
        )
        if (
            not self._valid_pull_request(payload, branch)
            or payload["state"] != "open"
            or payload["draft"] is not True
            or payload.get("title") != title
            or payload["base"]["ref"] != "main"
            or payload["base"].get("sha") != base
            or payload["head"]["sha"] != commit
        ):
            raise WatcherError("GitHub returned an ambiguous Draft PR creation response.")
        return payload["html_url"]

    def _request_json(
        self,
        url: str,
        *,
        query: dict[str, str] | None = None,
        allow_not_found: bool = False,
        data: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        payload = self._request_payload(
            url, query=query, allow_not_found=allow_not_found, data=data
        )
        if payload is None and allow_not_found:
            return None
        if not isinstance(payload, dict):
            raise WatcherError("GitHub API returned an invalid JSON object.")
        return payload

    def _request_list(self, url: str, *, query: dict[str, str]) -> list[Any]:
        payload = self._request_payload(url, query=query)
        if not isinstance(payload, list):
            raise WatcherError("GitHub API returned an invalid JSON array.")
        return payload

    def _request_payload(
        self,
        url: str,
        *,
        query: dict[str, str] | None = None,
        allow_not_found: bool = False,
        data: dict[str, Any] | None = None,
    ) -> Any | None:
        if query is not None:
            url = f"{url}?{urlencode(query)}"
        request = Request(
            url,
            data=None if data is None else json.dumps(data).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Accept": "application/vnd.github+json",
                "Authorization": f"Bearer {self._token}",
                "User-Agent": "noctalia-overlay-release-watcher",
                "X-GitHub-Api-Version": API_VERSION,
            },
        )
        try:
            with build_opener(NoRedirect()).open(request, timeout=20) as response:
                if response.status != (201 if data is not None else 200):
                    raise WatcherError("GitHub API returned an unexpected HTTP status.")
                payload = json.load(response, object_pairs_hook=_unique_json_object)
        except HTTPError as error:
            if allow_not_found and error.code == 404:
                return None
            raise WatcherError(
                f"GitHub API request failed with HTTP {error.code}."
            ) from error
        except URLError as error:
            raise WatcherError("GitHub API transport failed.") from error
        except (OSError, ValueError, http.client.HTTPException) as error:
            raise WatcherError("GitHub API returned an unreadable response.") from error
        return payload


def _unique_json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    payload = dict(pairs)
    if len(payload) != len(pairs):
        raise WatcherError("GitHub API returned a duplicate JSON field.")
    return payload


