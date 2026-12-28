"""SourceOperations responsibilities for the GitHub REST provider."""

import re
from urllib.parse import quote

from hub.application.interfaces.delivery import GitHubCommit
from hub.application.interfaces.source_control import GitHubInstallation
from hub.application.shared.errors import HubApplicationError
from hub.infra.github.client import GitHubClient

_REPOSITORY_PATH = re.compile(r"[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}\Z")


class GitHubSource:
    def __init__(self, client: GitHubClient) -> None:
        self.client = client

    async def resolve_commit(
        self, credential: GitHubInstallation, repository: str, ref: str
    ) -> GitHubCommit:
        if not ref or len(ref) > 255:
            raise HubApplicationError(
                "source_ref_invalid", "Source reference is invalid", kind="invalid"
            )
        data = await self.client.request(
            credential,
            "GET",
            f"/repos/{repository}/commits/{quote(ref, safe='')}",
        )
        sha = self.client.required_string(self.client.response_object(data).get("sha"))
        if not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", sha):
            raise self.client.invalid_response()
        return GitHubCommit(sha=sha)
