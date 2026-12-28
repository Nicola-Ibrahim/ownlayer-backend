"""RepositoryOperations responsibilities for the GitHub REST provider."""

import asyncio
import re

from hub.application.interfaces.source_control import (
    GitHubAuthorizationProvider,
    GitHubAvailableRepositoryPage,
    GitHubInstallation,
    GitHubRepository,
)
from hub.application.shared.errors import HubApplicationError
from hub.infra.github.client import GitHubClient

_MAX_GITHUB_LIST_PAGES = 100
_REPOSITORY_PATH = re.compile(r"[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}\Z")


class GitHubRepositories:
    def __init__(
        self,
        client: GitHubClient,
        authorization: GitHubAuthorizationProvider,
    ) -> None:
        self.client = client
        self.authorization = authorization

    async def list_available_repositories(
        self,
        installation: GitHubInstallation,
        *,
        github_user_id: int,
        github_user_login: str,
        connected_provider_repository_ids: frozenset[str],
        offset: int,
        limit: int,
    ) -> GitHubAvailableRepositoryPage:
        if offset < 0 or limit < 1:
            raise ValueError("offset must be non-negative and limit must be positive")
        available: list[GitHubRepository] = []
        provider_offset = offset
        while len(available) <= limit:
            provider_page = await self.list_repositories(
                installation, offset=provider_offset, limit=100
            )
            if not provider_page:
                break
            indexed_candidates = tuple(
                (provider_offset + index, repository)
                for index, repository in enumerate(provider_page)
                if repository.provider_repository_id not in connected_provider_repository_ids
            )
            provider_offset += len(provider_page)
            for start in range(0, len(indexed_candidates), 8):
                batch = indexed_candidates[start : start + 8]
                permissions = await asyncio.gather(
                    *(
                        self.authorization.has_repository_write_access(
                            installation,
                            repository.slug,
                            github_user_id,
                            github_user_login,
                        )
                        for _, repository in batch
                    )
                )
                for (repository_offset, repository), has_write_access in zip(
                    batch, permissions, strict=True
                ):
                    if has_write_access:
                        available.append(repository)
                        if len(available) > limit:
                            return GitHubAvailableRepositoryPage(
                                repositories=tuple(available[:limit]),
                                has_more=True,
                                next_offset=repository_offset,
                            )
            if len(provider_page) < 100:
                break
        return GitHubAvailableRepositoryPage(
            repositories=tuple(available[:limit]), has_more=False, next_offset=None
        )

    async def list_repositories(
        self,
        credential: GitHubInstallation,
        *,
        offset: int | None = None,
        limit: int | None = None,
    ) -> tuple[GitHubRepository, ...]:
        rows = await self.client.list_items(
            credential,
            "/installation/repositories",
            response_key="repositories",
            params={"sort": "created", "direction": "asc"},
            offset=offset,
            limit=limit,
        )
        repositories: list[GitHubRepository] = []
        for item in rows:
            owner = item.get("full_name")
            repository_id = item.get("id")
            url = item.get("html_url")
            branch = item.get("default_branch")
            private = item.get("private")
            description = item.get("description")
            if (
                not isinstance(owner, str)
                or isinstance(repository_id, bool)
                or not isinstance(repository_id, int)
                or repository_id < 1
                or not isinstance(url, str)
                or not isinstance(branch, str)
                or not isinstance(private, bool)
                or (description is not None and not isinstance(description, str))
            ):
                raise self.client.invalid_response()
            repositories.append(
                GitHubRepository(
                    provider_repository_id=str(repository_id),
                    slug=owner.casefold(),
                    web_url=url,
                    default_branch=branch or "main",
                    private=private,
                    description=description,
                )
            )
        return tuple(repositories)

    async def get_repository(
        self, installation: GitHubInstallation, provider_repository_id: str
    ) -> GitHubRepository | None:
        if not provider_repository_id or not provider_repository_id.isdecimal():
            return None
        try:
            data = await self.client.request(
                installation, "GET", f"/repositories/{provider_repository_id}"
            )
        except HubApplicationError as error:
            if error.kind == "not_found":
                return None
            raise
        item = self.client.response_object(data)
        repository_id = item.get("id")
        slug = item.get("full_name")
        web_url = item.get("html_url")
        default_branch = item.get("default_branch")
        private = item.get("private")
        description = item.get("description")
        if (
            isinstance(repository_id, bool)
            or not isinstance(repository_id, int)
            or repository_id < 1
            or str(repository_id) != provider_repository_id
            or not isinstance(slug, str)
            or not _REPOSITORY_PATH.fullmatch(slug)
            or not isinstance(web_url, str)
            or not isinstance(default_branch, str)
            or not default_branch
            or not isinstance(private, bool)
            or (description is not None and not isinstance(description, str))
        ):
            raise self.client.invalid_response()
        return GitHubRepository(
            provider_repository_id=str(repository_id),
            slug=slug.casefold(),
            web_url=web_url,
            default_branch=default_branch,
            private=private,
            description=description,
        )
