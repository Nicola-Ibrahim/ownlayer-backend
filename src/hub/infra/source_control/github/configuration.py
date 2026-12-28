"""GitHub repository configuration publication and validation constants."""

import binascii
import re
from base64 import b64decode, b64encode
from urllib.parse import quote

from hub.application.interfaces.delivery import GitHubPullRequest
from hub.application.interfaces.source_control import (
    GitHubInstallation,
    SourceArchiveContent,
)
from hub.application.shared.errors import HubApplicationError
from hub.integrations.github.client import GitHubClient

_REPOSITORY_PATH = re.compile(r"[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}\Z")


class GitHubConfiguration:
    def __init__(self, client: GitHubClient) -> None:
        self.client = client

    async def create_configuration_pull_request(
        self,
        credential: GitHubInstallation,
        *,
        repository: str,
        default_branch: str,
        branch: str,
        title: str,
        body: str,
        files: tuple[SourceArchiveContent, ...],
    ) -> GitHubPullRequest:
        """Publish generated files on a branch for customer review before merge."""
        if (
            not _REPOSITORY_PATH.fullmatch(repository)
            or ".." in repository
            or not default_branch
            or len(default_branch) > 255
            or not re.fullmatch(r"developers-hub/config-[0-9a-f]{16,64}", branch)
            or not title.strip()
            or len(title) > 256
            or len(body) > 5_000
            or not files
            or len({item.path for item in files}) != len(files)
        ):
            raise HubApplicationError(
                "configuration_pull_request_invalid",
                "Generated repository configuration is invalid",
                kind="invalid",
            )
        for item in files:
            if (
                not item.path
                or item.path.startswith("/")
                or "\\" in item.path
                or any(part in {"", ".", ".."} for part in item.path.split("/"))
                or any(ord(char) < 32 or ord(char) == 127 for char in item.path)
                or not isinstance(item.content, bytes)
                or not item.content
            ):
                raise HubApplicationError(
                    "configuration_pull_request_invalid",
                    "Generated repository configuration is invalid",
                    kind="invalid",
                )

        owner = repository.split("/", 1)[0]
        base_ref = self.client.response_object(
            await self.client.request(
                credential,
                "GET",
                f"/repos/{repository}/git/ref/heads/{quote(default_branch, safe='/')}",
            )
        )
        base_object = base_ref.get("object")
        base_sha = base_object.get("sha") if isinstance(base_object, dict) else None
        if not isinstance(base_sha, str) or not re.fullmatch(r"[0-9a-f]{40,64}", base_sha):
            raise self.client.invalid_response()
        base_commit = self.client.response_object(
            await self.client.request(
                credential, "GET", f"/repos/{repository}/git/commits/{base_sha}"
            )
        )
        base_tree = base_commit.get("tree")
        base_tree_sha = base_tree.get("sha") if isinstance(base_tree, dict) else None
        if not isinstance(base_tree_sha, str) or not re.fullmatch(
            r"[0-9a-f]{40,64}", base_tree_sha
        ):
            raise self.client.invalid_response()

        existing_pr = await self._configuration_pull_request(credential, repository, owner, branch)
        base_tree_data = self.client.response_object(
            await self.client.request(
                credential,
                "GET",
                f"/repos/{repository}/git/trees/{base_tree_sha}",
                params={"recursive": "1"},
            )
        )
        entries = base_tree_data.get("tree")
        if base_tree_data.get("truncated") is True or not isinstance(entries, list):
            raise self.client.invalid_response()
        existing_blobs: dict[str, str] = {}
        for row in entries:
            if not isinstance(row, dict):
                raise self.client.invalid_response()
            path, blob_sha = row.get("path"), row.get("sha")
            if not isinstance(path, str):
                continue
            if row.get("type") != "blob" or not isinstance(blob_sha, str):
                continue
            if not re.fullmatch(r"[0-9a-f]{40,64}", blob_sha):
                raise self.client.invalid_response()
            existing_blobs[path] = blob_sha

        publication_files: list[SourceArchiveContent] = []
        for item in files:
            existing_blob_sha = existing_blobs.get(item.path)
            if existing_blob_sha is None:
                publication_files.append(item)
                continue
            existing_content = await self._read_configuration_blob(
                credential, repository, existing_blob_sha
            )
            if existing_content != item.content:
                raise HubApplicationError(
                    "configuration_file_conflict",
                    "Generated configuration conflicts with an existing customer file; "
                    "the file was left unchanged",
                    kind="conflict",
                )
        if not publication_files:
            raise HubApplicationError(
                "configuration_already_present",
                "All generated configuration files already exist with the reviewed content",
                kind="conflict",
            )
        publication = tuple(publication_files)
        try:
            branch_ref = self.client.response_object(
                await self.client.request(
                    credential,
                    "GET",
                    f"/repos/{repository}/git/ref/heads/{quote(branch, safe='/')}",
                )
            )
        except HubApplicationError as error:
            if error.code != "provider_resource_not_found":
                raise
            branch_ref = {}
        branch_object = branch_ref.get("object")
        branch_sha = branch_object.get("sha") if isinstance(branch_object, dict) else None
        if branch_sha is not None:
            if not isinstance(branch_sha, str) or not re.fullmatch(r"[0-9a-f]{40,64}", branch_sha):
                raise self.client.invalid_response()
            if not await self._configuration_branch_matches(
                credential, repository, base_sha, branch_sha, publication, set(existing_blobs)
            ):
                raise HubApplicationError(
                    "configuration_branch_conflict",
                    "The generated configuration branch already exists with different content",
                    kind="conflict",
                )
            if existing_pr is not None and existing_pr.head_commit_sha != branch_sha:
                raise HubApplicationError(
                    "configuration_branch_conflict",
                    "The open configuration pull request no longer matches its branch",
                    kind="conflict",
                )
            if existing_pr is not None:
                return existing_pr
        else:
            if existing_pr is not None:
                raise self.client.invalid_response()
            tree_entries: list[dict[str, object]] = []
            for item in publication:
                blob = self.client.response_object(
                    await self.client.request(
                        credential,
                        "POST",
                        f"/repos/{repository}/git/blobs",
                        json={
                            "content": b64encode(item.content).decode("ascii"),
                            "encoding": "base64",
                        },
                        expected={201},
                    )
                )
                blob_sha = self.client.required_string(blob.get("sha"))
                if not re.fullmatch(r"[0-9a-f]{40,64}", blob_sha):
                    raise self.client.invalid_response()
                tree_entries.append(
                    {"path": item.path, "mode": "100644", "type": "blob", "sha": blob_sha}
                )
            tree = self.client.response_object(
                await self.client.request(
                    credential,
                    "POST",
                    f"/repos/{repository}/git/trees",
                    json={"base_tree": base_tree_sha, "tree": tree_entries},
                    expected={201},
                )
            )
            tree_sha = self.client.required_string(tree.get("sha"))
            commit = self.client.response_object(
                await self.client.request(
                    credential,
                    "POST",
                    f"/repos/{repository}/git/commits",
                    json={"message": title, "tree": tree_sha, "parents": [base_sha]},
                    expected={201},
                )
            )
            branch_sha = self.client.required_string(commit.get("sha"))
            if not re.fullmatch(r"[0-9a-f]{40,64}", branch_sha):
                raise self.client.invalid_response()
            await self.client.request(
                credential,
                "POST",
                f"/repos/{repository}/git/refs",
                json={"ref": f"refs/heads/{branch}", "sha": branch_sha},
                expected={201},
            )

        try:
            data = await self.client.request(
                credential,
                "POST",
                f"/repos/{repository}/pulls",
                json={"title": title, "body": body, "head": branch, "base": default_branch},
                expected={201},
            )
        except HubApplicationError as error:
            if error.code not in {"provider_unavailable", "provider_request_invalid"}:
                raise
            recovered = await self._configuration_pull_request(
                credential, repository, owner, branch
            )
            if recovered is None:
                raise
            return recovered
        return GitHubClient.pull_request(self.client.response_object(data))

    async def _read_configuration_blob(
        self, credential: GitHubInstallation, repository: str, blob_sha: str
    ) -> bytes:
        data = self.client.response_object(
            await self.client.request(
                credential, "GET", f"/repos/{repository}/git/blobs/{blob_sha}"
            )
        )
        content, encoding, size = data.get("content"), data.get("encoding"), data.get("size")
        if (
            not isinstance(content, str)
            or encoding != "base64"
            or not isinstance(size, int)
            or isinstance(size, bool)
            or size < 0
            or size > 1_000_000
        ):
            raise self.client.invalid_response()
        compact_content = "".join(content.split())
        if len(compact_content) > 1_333_336:
            raise self.client.invalid_response()
        try:
            decoded = b64decode(compact_content, validate=True)
        except (ValueError, binascii.Error) as error:
            raise self.client.invalid_response() from error
        if len(decoded) != size:
            raise self.client.invalid_response()
        return decoded

    async def _configuration_pull_request(
        self, credential: GitHubInstallation, repository: str, owner: str, branch: str
    ) -> GitHubPullRequest | None:
        data = await self.client.request(
            credential,
            "GET",
            f"/repos/{repository}/pulls",
            params={"head": f"{owner}:{branch}", "state": "all", "per_page": 100},
        )
        if not isinstance(data, list):
            raise self.client.invalid_response()
        rows: list[GitHubPullRequest] = []
        for item in data:
            if not isinstance(item, dict):
                raise self.client.invalid_response()
            rows.append(self.client.pull_request(item))
        matches = [item for item in rows if item.head_branch == branch]
        if len(matches) > 1:
            raise self.client.invalid_response()
        if not matches:
            return None
        if matches[0].state != "open":
            raise HubApplicationError(
                "configuration_pull_request_closed",
                "The existing configuration pull request is closed",
                kind="conflict",
            )
        return matches[0]

    async def _configuration_branch_matches(
        self,
        credential: GitHubInstallation,
        repository: str,
        base_sha: str,
        branch_sha: str,
        files: tuple[SourceArchiveContent, ...],
        existing_paths: set[str],
    ) -> bool:
        commit = self.client.response_object(
            await self.client.request(
                credential, "GET", f"/repos/{repository}/git/commits/{branch_sha}"
            )
        )
        parents = commit.get("parents")
        if (
            not isinstance(parents, list)
            or len(parents) != 1
            or not isinstance(parents[0], dict)
            or parents[0].get("sha") != base_sha
        ):
            return False
        tree = commit.get("tree")
        tree_sha = tree.get("sha") if isinstance(tree, dict) else None
        if not isinstance(tree_sha, str) or not re.fullmatch(r"[0-9a-f]{40,64}", tree_sha):
            raise self.client.invalid_response()
        data = self.client.response_object(
            await self.client.request(
                credential,
                "GET",
                f"/repos/{repository}/git/trees/{tree_sha}",
                params={"recursive": "1"},
            )
        )
        entries = data.get("tree")
        if data.get("truncated") is True or not isinstance(entries, list):
            raise self.client.invalid_response()
        comparison = self.client.response_object(
            await self.client.request(
                credential,
                "GET",
                f"/repos/{repository}/compare/{base_sha}...{branch_sha}",
            )
        )
        changed_files = comparison.get("files")
        if comparison.get("total_commits") != 1 or not isinstance(changed_files, list):
            return False
        expected_statuses = {
            item.path: ("modified" if item.path in existing_paths else "added") for item in files
        }
        actual_statuses: dict[str, str] = {}
        for changed in changed_files:
            if not isinstance(changed, dict):
                raise self.client.invalid_response()
            name, status = changed.get("filename"), changed.get("status")
            if not isinstance(name, str) or status not in {"added", "modified"}:
                return False
            actual_statuses[name] = status
        if actual_statuses != expected_statuses or len(changed_files) != len(expected_statuses):
            return False
        by_path = {
            row.get("path"): row
            for row in entries
            if isinstance(row, dict) and isinstance(row.get("path"), str)
        }
        for source_file in files:
            entry = by_path.get(source_file.path)
            blob_sha = entry.get("sha") if isinstance(entry, dict) else None
            if not isinstance(blob_sha, str) or not re.fullmatch(r"[0-9a-f]{40,64}", blob_sha):
                return False
            blob = self.client.response_object(
                await self.client.request(
                    credential, "GET", f"/repos/{repository}/git/blobs/{blob_sha}"
                )
            )
            content, encoding = blob.get("content"), blob.get("encoding")
            if not isinstance(content, str) or encoding != "base64":
                raise self.client.invalid_response()
            try:
                actual = b64decode(content, validate=False)
            except ValueError as error:
                raise self.client.invalid_response() from error
            if actual != source_file.content:
                return False
        return True
