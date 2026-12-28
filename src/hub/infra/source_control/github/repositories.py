"""RepositoryOperations responsibilities for the GitHub REST provider."""

import asyncio
import base64
import json
import re
from urllib.parse import quote
from uuid import UUID

from hub.application.interfaces.source_control import (
    MAX_SOURCE_IMPORT_CONTENT_BYTES,
    GitHubAuthorizationProvider,
    GitHubAvailableRepositoryPage,
    GitHubInstallation,
    GitHubRepository,
    SourceArchiveContent,
)
from hub.application.shared.errors import HubApplicationError
from hub.integrations.github.client import GitHubClient

_MAX_GITHUB_LIST_PAGES = 100
_REPOSITORY_PATH = re.compile(r"[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}\Z")


class GitHubRepositories:
    def __init__(
        self,
        client: GitHubClient,
        authorization: GitHubAuthorizationProvider,
    ) -> None:
        self.client = client
        self._authorization = authorization
        self._repository_authorization = authorization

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
                        self._repository_authorization.has_repository_write_access(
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

    async def _repository_creation_path(self, credential: GitHubInstallation, account: str) -> str:
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", account):
            raise HubApplicationError(
                "connector_account_invalid", "GitHub account is invalid", kind="invalid"
            )
        installation = await self._authorization.verify_installation(credential.installation_id)
        if installation.suspended:
            raise HubApplicationError(
                "installation_suspended", "GitHub App installation is suspended", kind="unavailable"
            )
        if installation.login.casefold() != account.casefold():
            raise HubApplicationError(
                "connector_account_mismatch",
                "GitHub installation does not match the connected account",
                kind="conflict",
            )
        if installation.account_type == "Organization":
            return f"/orgs/{quote(installation.login, safe='')}/repos"
        return "/user/repos"

    async def list_repositories(
        self,
        credential: GitHubInstallation,
        *,
        offset: int | None = None,
        limit: int | None = None,
    ) -> tuple[GitHubRepository, ...]:
        if (offset is None) != (limit is None) or (offset is not None and offset < 0):
            raise ValueError("offset and limit must be provided together")
        if limit is not None and limit < 1:
            raise ValueError("limit must be positive")
        client, headers = await self.client.authenticated_client(credential)
        path = "/installation/repositories"
        found: list[GitHubRepository] = []
        page = 1 if offset is None else offset // 100 + 1
        skip = 0 if offset is None else offset % 100
        if page > _MAX_GITHUB_LIST_PAGES:
            raise self.client.list_too_large()
        async with client:
            while page <= _MAX_GITHUB_LIST_PAGES:
                response = await client.get(
                    path,
                    headers=headers,
                    params={"per_page": 100, "page": page, "sort": "created", "direction": "asc"},
                )
                self.client.check_response(response)
                data = response.json()
                repositories = data.get("repositories") if isinstance(data, dict) else None
                if not isinstance(repositories, list):
                    raise self.client.invalid_response()
                page_repositories = repositories[skip:]
                skip = 0
                for item in page_repositories:
                    if not isinstance(item, dict):
                        raise self.client.invalid_response()
                    owner = item.get("full_name")
                    repo_id = item.get("id")
                    url = item.get("html_url")
                    branch = item.get("default_branch")
                    private = item.get("private")
                    description = item.get("description")
                    if (
                        isinstance(owner, str)
                        and isinstance(repo_id, int)
                        and not isinstance(repo_id, bool)
                        and repo_id > 0
                        and isinstance(url, str)
                        and isinstance(branch, str)
                        and isinstance(private, bool)
                        and (description is None or isinstance(description, str))
                    ):
                        found.append(
                            GitHubRepository(
                                provider_repository_id=str(repo_id),
                                slug=owner.casefold(),
                                web_url=url,
                                default_branch=branch or "main",
                                private=private,
                                description=description,
                            )
                        )
                        if limit is not None and len(found) >= limit:
                            break
                    else:
                        raise self.client.invalid_response()
                if limit is not None and len(found) >= limit:
                    break
                if len(repositories) < 100:
                    break
                page += 1
            else:
                raise self.client.list_too_large()
        return tuple(found)

    async def get_repository(
        self, installation: GitHubInstallation, provider_repository_id: str
    ) -> GitHubRepository | None:
        if not provider_repository_id or not provider_repository_id.isdecimal():
            return None
        return next(
            (
                repository
                for repository in await self.list_repositories(installation)
                if repository.provider_repository_id == provider_repository_id
            ),
            None,
        )

    async def create_private_repository(
        self,
        credential: GitHubInstallation,
        account: str,
        name: str,
        description: str | None,
        *,
        operation_id: UUID,
    ) -> GitHubRepository:
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", account) or not re.fullmatch(
            r"[A-Za-z0-9_.-]{1,100}", name
        ):
            raise HubApplicationError(
                "repository_name_invalid", "ConnectedRepository name is invalid", kind="invalid"
            )
        expected_slug = f"{account}/{name}".casefold()
        marker = f"[developers-hub-create:{operation_id.hex}]"
        marked_description = " ".join(value for value in (description or "", marker) if value)

        def verify_existing(repository: GitHubRepository) -> GitHubRepository:
            if not repository.private or not (repository.description or "").endswith(marker):
                raise HubApplicationError(
                    "repository_name_conflict",
                    "A repository already uses this name and is not this creation request",
                    kind="conflict",
                )
            return repository

        path = await self._repository_creation_path(credential, account)
        existing = next(
            (
                repository
                for repository in await self.list_repositories(credential)
                if repository.slug.casefold() == expected_slug
            ),
            None,
        )
        if existing is not None:
            return verify_existing(existing)

        try:
            data = await self.client.request(
                credential,
                "POST",
                path,
                json={"name": name, "private": True, "description": marked_description},
                expected={201},
            )
        except HubApplicationError as error:
            if error.code not in {"provider_unavailable", "provider_request_invalid"}:
                raise
            existing = next(
                (
                    repository
                    for repository in await self.list_repositories(credential)
                    if repository.slug.casefold() == expected_slug
                ),
                None,
            )
            if existing is None:
                raise
            try:
                return verify_existing(existing)
            except HubApplicationError as conflict:
                raise conflict from error
        if not isinstance(data, dict):
            raise self.client.invalid_response()
        repository_id = data.get("id")
        slug = data.get("full_name")
        web_url = data.get("html_url")
        default_branch = data.get("default_branch")
        private = data.get("private")
        if (
            isinstance(repository_id, bool)
            or not isinstance(repository_id, int)
            or repository_id < 1
            or not isinstance(slug, str)
            or not _REPOSITORY_PATH.fullmatch(slug)
            or slug.casefold() != expected_slug
            or not isinstance(web_url, str)
            or not isinstance(default_branch, str)
            or not default_branch
            or private is not True
        ):
            raise self.client.invalid_response()
        return GitHubRepository(
            provider_repository_id=str(repository_id),
            slug=slug.casefold(),
            web_url=web_url,
            default_branch=default_branch,
            private=True,
            description=description,
        )

    async def import_private_repository(
        self,
        credential: GitHubInstallation,
        *,
        account: str,
        name: str,
        description: str | None,
        import_id: UUID,
        archive_sha256: str,
        files: tuple[SourceArchiveContent, ...],
    ) -> GitHubRepository:
        if (
            not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", name)
            or not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", account)
            or not re.fullmatch(r"[0-9a-f]{64}", archive_sha256)
            or not isinstance(import_id, UUID)
            or not files
            or len(files) > 2_000
        ):
            raise HubApplicationError(
                "source_import_invalid", "Source import request is invalid", kind="invalid"
            )
        expected_slug = f"{account}/{name}".casefold()
        marker = f"[developers-hub-import:{import_id}:{archive_sha256}]"
        marker_path = ".developers-hub/source-import.json"
        if any(file.path == marker_path for file in files):
            raise HubApplicationError(
                "source_import_path_reserved",
                "The source archive contains a reserved import metadata path",
                kind="invalid",
            )
        content_bytes = sum(len(file.content) for file in files)
        if content_bytes > MAX_SOURCE_IMPORT_CONTENT_BYTES:
            raise self.client.archive_too_large()
        if len({file.path for file in files}) != len(files):
            raise HubApplicationError(
                "source_import_invalid", "Source import file paths are duplicated", kind="invalid"
            )

        existing = next(
            (
                repository
                for repository in await self.list_repositories(credential)
                if repository.slug.casefold() == expected_slug
            ),
            None,
        )
        if existing is None:
            repository_description = "\n\n".join(
                value for value in (description or "", marker) if value
            )
            try:
                created = await self.client.request(
                    credential,
                    "POST",
                    await self._repository_creation_path(credential, account),
                    json={
                        "name": name,
                        "private": True,
                        "description": repository_description,
                        "auto_init": False,
                    },
                    expected={201},
                )
            except HubApplicationError as error:
                if error.code not in {"provider_unavailable", "provider_request_invalid"}:
                    raise
                existing = next(
                    (
                        repository
                        for repository in await self.list_repositories(credential)
                        if repository.slug.casefold() == expected_slug
                    ),
                    None,
                )
                if (
                    existing is None
                    or not existing.private
                    or marker not in (existing.description or "")
                ):
                    raise
            else:
                created_repository = self._created_repository(created)
                if created_repository.slug.casefold() != expected_slug:
                    raise HubApplicationError(
                        "provider_repository_mismatch",
                        "GitHub created a repository outside the connected account",
                        kind="conflict",
                    )
                existing = created_repository
        if existing is None or not existing.private:
            raise HubApplicationError(
                "repository_name_conflict",
                "A private repository with this name is unavailable for source import",
                kind="conflict",
            )
        if existing.slug.casefold() != expected_slug:
            raise HubApplicationError(
                "provider_repository_mismatch",
                "GitHub repository does not match the connected account",
                kind="conflict",
            )

        if await self._import_marker_matches(
            credential, expected_slug, existing, marker_path, import_id, archive_sha256
        ):
            return existing
        if marker not in (existing.description or ""):
            raise HubApplicationError(
                "repository_name_conflict",
                "A repository with this name already exists and is not this import",
                kind="conflict",
            )
        if await self._branch_exists(credential, expected_slug, existing.default_branch):
            raise HubApplicationError(
                "repository_name_conflict",
                "The target repository has commits unrelated to this source import",
                kind="conflict",
            )

        tree_entries: list[dict[str, object]] = []
        for source_file in files:
            blob = await self.client.request(
                credential,
                "POST",
                f"/repos/{expected_slug}/git/blobs",
                json={
                    "content": base64.b64encode(source_file.content).decode("ascii"),
                    "encoding": "base64",
                },
                expected={201},
            )
            blob_sha = self.client.required_string(self.client.response_object(blob).get("sha"))
            if not re.fullmatch(r"[0-9a-f]{40,64}", blob_sha):
                raise self.client.invalid_response()
            tree_entries.append(
                {
                    "path": source_file.path,
                    "mode": "100755" if source_file.executable else "100644",
                    "type": "blob",
                    "sha": blob_sha,
                }
            )
        marker_content = json.dumps(
            {"import_id": str(import_id), "archive_sha256": archive_sha256},
            sort_keys=True,
            separators=(",", ":"),
        )
        marker_blob = await self.client.request(
            credential,
            "POST",
            f"/repos/{expected_slug}/git/blobs",
            json={"content": marker_content, "encoding": "utf-8"},
            expected={201},
        )
        marker_sha = self.client.required_string(
            self.client.response_object(marker_blob).get("sha")
        )
        if not re.fullmatch(r"[0-9a-f]{40,64}", marker_sha):
            raise self.client.invalid_response()
        tree_entries.append(
            {"path": marker_path, "mode": "100644", "type": "blob", "sha": marker_sha}
        )
        tree = await self.client.request(
            credential,
            "POST",
            f"/repos/{expected_slug}/git/trees",
            json={"tree": tree_entries},
            expected={201},
        )
        tree_sha = self.client.required_string(self.client.response_object(tree).get("sha"))
        commit = await self.client.request(
            credential,
            "POST",
            f"/repos/{expected_slug}/git/commits",
            json={
                "message": f"Import source archive {archive_sha256[:12]}",
                "tree": tree_sha,
                "parents": [],
            },
            expected={201},
        )
        commit_sha = self.client.required_string(self.client.response_object(commit).get("sha"))
        try:
            await self.client.request(
                credential,
                "POST",
                f"/repos/{expected_slug}/git/refs",
                json={"ref": f"refs/heads/{existing.default_branch}", "sha": commit_sha},
                expected={201},
            )
        except HubApplicationError as error:
            if error.code not in {"provider_unavailable", "provider_request_invalid"}:
                raise
            if not await self._import_marker_matches(
                credential, expected_slug, existing, marker_path, import_id, archive_sha256
            ):
                raise
        try:
            await self.client.request(
                credential,
                "PATCH",
                f"/repos/{expected_slug}",
                json={"description": description or ""},
            )
        except HubApplicationError:
            # The imported commit is complete and recoverable through its marker file.
            # A restricted token may not be allowed to clean up repository metadata.
            pass
        return existing

    @classmethod
    def _created_repository(cls, data: dict[str, object] | list[object]) -> GitHubRepository:
        row = GitHubClient.response_object(data)
        repository_id = row.get("id")
        slug = row.get("full_name")
        description = row.get("description")
        branch = row.get("default_branch")
        private = row.get("private")
        if (
            isinstance(repository_id, bool)
            or not isinstance(repository_id, int)
            or repository_id < 1
            or not isinstance(slug, str)
            or not _REPOSITORY_PATH.fullmatch(slug)
            or not isinstance(private, bool)
            or not private
            or (description is not None and not isinstance(description, str))
            or (branch is not None and not isinstance(branch, str))
        ):
            raise GitHubClient.invalid_response()
        return GitHubRepository(
            provider_repository_id=str(repository_id),
            slug=slug.casefold(),
            web_url=GitHubClient.https(row.get("html_url")),
            default_branch=branch or "main",
            private=True,
            description=description,
        )

    async def _branch_exists(
        self, credential: GitHubInstallation, repository: str, branch: str
    ) -> bool:
        encoded_branch = quote(branch, safe="")
        try:
            await self.client.request(
                credential, "GET", f"/repos/{repository}/branches/{encoded_branch}"
            )
        except HubApplicationError as error:
            if error.code == "provider_resource_not_found":
                return False
            raise
        return True

    async def _import_marker_matches(
        self,
        credential: GitHubInstallation,
        repository: str,
        info: GitHubRepository,
        marker_path: str,
        import_id: UUID,
        archive_sha256: str,
    ) -> bool:
        try:
            data = await self.client.request(
                credential,
                "GET",
                f"/repos/{repository}/contents/{marker_path}",
                params={"ref": info.default_branch},
            )
        except HubApplicationError as error:
            if error.code == "provider_resource_not_found":
                return False
            raise
        row = self.client.response_object(data)
        content = row.get("content")
        encoding = row.get("encoding")
        if not isinstance(content, str) or encoding != "base64":
            raise self.client.invalid_response()
        try:
            marker = json.loads(base64.b64decode(content, validate=False))
        except (ValueError, json.JSONDecodeError) as error:
            raise self.client.invalid_response() from error
        return isinstance(marker, dict) and marker == {
            "import_id": str(import_id),
            "archive_sha256": archive_sha256,
        }
