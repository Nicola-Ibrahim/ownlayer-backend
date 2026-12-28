"""GitHub repository branches and pull request queries."""

import re
from datetime import datetime

from hub.application.interfaces.delivery import (
    GitHubBranch,
    GitHubPullRequest,
    GitHubPullRequestReviewStatus,
)
from hub.application.interfaces.source_control import GitHubInstallation
from hub.application.shared.errors import HubApplicationError
from hub.infra.github.client import GitHubClient

_MAX_GITHUB_LIST_PAGES = 100


class GitHubPullRequests:
    def __init__(self, client: GitHubClient) -> None:
        self.client = client

    async def list_pull_requests(
        self,
        credential: GitHubInstallation,
        repository: str,
        state: str = "open",
        *,
        offset: int | None = None,
        limit: int | None = None,
    ) -> tuple[GitHubPullRequest, ...]:
        if state not in {"open", "closed", "all"}:
            raise HubApplicationError(
                "pull_request_state_invalid", "Pull request state is invalid", kind="invalid"
            )
        rows = await self.client.list_items(
            credential,
            f"/repos/{repository}/pulls",
            params={"state": state},
            offset=offset,
            limit=limit,
        )
        return tuple(self.client.pull_request(item) for item in rows)

    async def list_branches(
        self,
        credential: GitHubInstallation,
        repository: str,
        *,
        offset: int | None = None,
        limit: int | None = None,
    ) -> tuple[GitHubBranch, ...]:
        rows = await self.client.list_items(
            credential, f"/repos/{repository}/branches", offset=offset, limit=limit
        )
        branches: list[GitHubBranch] = []
        for item in rows:
            commit = item.get("commit")
            if not isinstance(commit, dict):
                raise self.client.invalid_response()
            sha = self.client.required_string(commit.get("sha"))
            if not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", sha):
                raise self.client.invalid_response()
            branches.append(
                GitHubBranch(name=self.client.required_string(item.get("name")), commit_sha=sha)
            )
        return tuple(branches)

    async def get_pull_request(
        self, credential: GitHubInstallation, repository: str, number: int
    ) -> GitHubPullRequest:
        if isinstance(number, bool) or not isinstance(number, int) or number < 1:
            raise HubApplicationError(
                "pull_request_invalid", "Pull request number is invalid", kind="invalid"
            )
        data = await self.client.request(credential, "GET", f"/repos/{repository}/pulls/{number}")
        return GitHubClient.pull_request(self.client.response_object(data))

    async def get_pull_request_review_status(
        self, credential: GitHubInstallation, repository: str, number: int
    ) -> GitHubPullRequestReviewStatus:
        if isinstance(number, bool) or not isinstance(number, int) or number < 1:
            raise HubApplicationError(
                "pull_request_invalid", "Pull request number is invalid", kind="invalid"
            )
        row = self.client.response_object(
            await self.client.request(credential, "GET", f"/repos/{repository}/pulls/{number}")
        )
        pull_request = self.client.pull_request(row)
        base = row.get("base")
        base_branch = base.get("ref") if isinstance(base, dict) else None
        merged = row.get("merged")
        if not isinstance(base_branch, str) or not base_branch or not isinstance(merged, bool):
            raise self.client.invalid_response()
        if merged and pull_request.state != "closed":
            raise self.client.invalid_response()

        latest_reviews: dict[str, tuple[datetime, int, str, str | None]] = {}
        sequence = 0
        for page in range(1, _MAX_GITHUB_LIST_PAGES + 1):
            data = await self.client.request(
                credential,
                "GET",
                f"/repos/{repository}/pulls/{number}/reviews",
                params={"per_page": 100, "page": page},
            )
            if not isinstance(data, list):
                raise self.client.invalid_response()
            for review in data:
                if not isinstance(review, dict):
                    raise self.client.invalid_response()
                reviewer = review.get("user")
                login = reviewer.get("login") if isinstance(reviewer, dict) else None
                state = review.get("state")
                submitted_at = review.get("submitted_at")
                commit_id = review.get("commit_id")
                if not isinstance(state, str) or (
                    commit_id is not None and not isinstance(commit_id, str)
                ):
                    raise self.client.invalid_response()
                sequence += 1
                if not isinstance(login, str) or not login or submitted_at is None:
                    continue
                submitted = self.client.datetime(submitted_at)
                login = login.casefold()
                previous = latest_reviews.get(login)
                if previous is None or (submitted, sequence) > (previous[0], previous[1]):
                    latest_reviews[login] = (submitted, sequence, state, commit_id)
            if len(data) < 100:
                break
        else:
            raise self.client.list_too_large()
        approved_count = sum(
            state == "APPROVED" and commit_id == pull_request.head_commit_sha
            for _, _, state, commit_id in latest_reviews.values()
        )
        return GitHubPullRequestReviewStatus(
            number=pull_request.number,
            state=pull_request.state,
            merged=merged,
            base_branch=base_branch,
            head_branch=pull_request.head_branch,
            head_commit_sha=pull_request.head_commit_sha,
            approved_review_count=approved_count,
            web_url=pull_request.web_url,
            updated_at=pull_request.updated_at,
        )
