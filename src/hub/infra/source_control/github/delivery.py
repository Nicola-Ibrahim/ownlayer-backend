"""DeliveryOperations responsibilities for the GitHub REST provider."""

import base64
import re
from datetime import datetime
from io import BytesIO
from urllib.parse import quote
from uuid import UUID
from zipfile import BadZipFile, ZipFile

from nacl.public import PublicKey, SealedBox

from hub.application.interfaces.delivery import (
    GitHubBranch,
    GitHubDeployment,
    GitHubDeploymentReference,
    GitHubExternalDeploymentReference,
    GitHubPullRequest,
    GitHubPullRequestReviewStatus,
    GitHubWorkflow,
    GitHubWorkflowRun,
)
from hub.application.interfaces.source_control import (
    GitHubDeploymentEnvironment,
    GitHubInstallation,
)
from hub.application.shared.errors import HubApplicationError
from hub.infra.source_control.github.client import GitHubClient

_DEVELOPERS_HUB_BUILD_TITLE = re.compile(
    r"Developers-Hub build ([0-9a-fA-F-]{36}) ([0-9a-fA-F-]{36})\Z"
)
_DEVELOPERS_HUB_DEPLOYMENT_TITLE = re.compile(
    r"Developers-Hub deploy ([0-9a-fA-F-]{36}) ([0-9a-fA-F-]{36})\Z"
)
_MAX_GITHUB_LIST_PAGES = 100


class GitHubDelivery:
    def __init__(self, client: GitHubClient) -> None:
        self.client = client

    async def _list_items(
        self,
        credential: GitHubInstallation,
        path: str,
        *,
        response_key: str | None = None,
        params: dict[str, str] | None = None,
        offset: int | None = None,
        limit: int | None = None,
    ) -> tuple[dict[str, object], ...]:
        if (offset is None) != (limit is None) or (offset is not None and offset < 0):
            raise ValueError("offset and limit must be provided together")
        if limit is not None and limit < 1:
            raise ValueError("limit must be positive")

        page = 1 if offset is None else offset // 100 + 1
        skip = 0 if offset is None else offset % 100
        if page > _MAX_GITHUB_LIST_PAGES:
            raise self.client.list_too_large()
        rows: list[dict[str, object]] = []
        while page <= _MAX_GITHUB_LIST_PAGES:
            request_params: dict[str, str | int | bool] = {"per_page": 100, "page": page}
            if params:
                request_params.update(params)
            data = await self.client.request(credential, "GET", path, params=request_params)
            if response_key is None:
                if not isinstance(data, list):
                    raise self.client.invalid_response()
                raw_items: list[dict[str, object]] = []
                for item in data:
                    if not isinstance(item, dict):
                        raise self.client.invalid_response()
                    raw_items.append(item)
                items = tuple(raw_items)
            else:
                items = self.client.response_items(data, response_key)
            page_items = items[skip:]
            skip = 0
            if limit is None:
                rows.extend(page_items)
            else:
                rows.extend(page_items[: max(0, limit - len(rows))])
                if len(rows) >= limit:
                    break
            if len(items) < 100:
                break
            page += 1
        else:
            raise self.client.list_too_large()
        return tuple(rows)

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
        rows = await self._list_items(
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
        rows = await self._list_items(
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

    async def list_workflows(
        self,
        credential: GitHubInstallation,
        repository: str,
        *,
        offset: int | None = None,
        limit: int | None = None,
    ) -> tuple[GitHubWorkflow, ...]:
        rows = await self._list_items(
            credential,
            f"/repos/{repository}/actions/workflows",
            response_key="workflows",
            offset=offset,
            limit=limit,
        )
        return tuple(self._workflow(row) for row in rows)

    async def list_workflow_runs(
        self,
        credential: GitHubInstallation,
        repository: str,
        workflow_id: str | None,
        *,
        offset: int | None = None,
        limit: int | None = None,
    ) -> tuple[GitHubWorkflowRun, ...]:
        path = (
            f"/repos/{repository}/actions/runs"
            if workflow_id is None
            else (f"/repos/{repository}/actions/workflows/{workflow_id}/runs")
        )
        rows = await self._list_items(
            credential,
            path,
            response_key="workflow_runs",
            offset=offset,
            limit=limit,
        )
        return tuple(self._workflow_run(row) for row in rows)

    async def get_workflow_run(
        self, credential: GitHubInstallation, repository: str, run_id: str
    ) -> GitHubWorkflowRun:
        data = await self.client.request(
            credential, "GET", f"/repos/{repository}/actions/runs/{run_id}"
        )
        return self._workflow_run(self.client.response_object(data))

    async def get_workflow_logs(
        self, credential: GitHubInstallation, repository: str, run_id: str
    ) -> tuple[tuple[str, str], ...]:
        client, headers = await self.client.authenticated_client(credential, follow_redirects=True)
        chunks: list[bytes] = []
        size = 0
        async with client:
            async with client.stream(
                "GET", f"/repos/{repository}/actions/runs/{run_id}/logs", headers=headers
            ) as response:
                self.client.check_response(response)
                async for chunk in response.aiter_bytes():
                    size += len(chunk)
                    if size > 25_000_000:
                        raise HubApplicationError(
                            "workflow_logs_too_large",
                            "Workflow logs exceed the size limit",
                            kind="response_too_large",
                        )
                    chunks.append(chunk)
        try:
            with ZipFile(BytesIO(b"".join(chunks))) as archive:
                logs = []
                expanded_size = 0
                for name in archive.namelist():
                    if name.endswith("/"):
                        continue
                    info = archive.getinfo(name)
                    expanded_size += info.file_size
                    if expanded_size > 25_000_000:
                        raise HubApplicationError(
                            "workflow_logs_too_large",
                            "Workflow logs exceed the size limit",
                            kind="response_too_large",
                        )
                    data = archive.read(name)
                    logs.append((name, data.decode("utf-8", errors="replace")))
                return tuple(logs)
        except (BadZipFile, OSError) as error:
            raise self.client.invalid_response() from error

    async def trigger_workflow(
        self,
        credential: GitHubInstallation,
        repository: str,
        workflow_id: str,
        branch: str,
        inputs: dict[str, str],
    ) -> str | None:
        response = await self.client.request(
            credential,
            "POST",
            f"/repos/{repository}/actions/workflows/{workflow_id}/dispatches",
            json={"ref": branch, "inputs": inputs, "return_run_details": True},
            expected={200, 204},
        )
        if response == {}:
            return None
        if not isinstance(response, dict):
            raise self.client.invalid_response()
        return self.client.identifier(response.get("workflow_run_id"))

    async def retry_workflow(
        self, credential: GitHubInstallation, repository: str, run_id: str
    ) -> None:
        await self.client.request(
            credential,
            "POST",
            f"/repos/{repository}/actions/runs/{run_id}/rerun",
            expected={201},
        )

    async def cancel_workflow(
        self, credential: GitHubInstallation, repository: str, run_id: str
    ) -> None:
        await self.client.request(
            credential,
            "POST",
            f"/repos/{repository}/actions/runs/{run_id}/cancel",
            expected={202},
        )

    async def configure_deployment_environment(
        self,
        credential: GitHubInstallation,
        repository: str,
        environment: GitHubDeploymentEnvironment,
    ) -> None:
        if not isinstance(environment, GitHubDeploymentEnvironment):
            raise HubApplicationError(
                "deployment_environment_invalid",
                "GitHub deployment environment configuration is invalid",
                kind="invalid",
            )
        owner, repository_name = self._repository_path(repository)
        base = f"/repos/{quote(owner, safe='')}/{quote(repository_name, safe='')}"
        environment_path = f"{base}/environments/{quote(environment.name, safe='')}"
        try:
            existing = self.client.response_object(
                await self.client.request(credential, "GET", environment_path)
            )
        except HubApplicationError as error:
            if error.code != "provider_resource_not_found":
                raise
            existing = None

        reviewer_rows = self._environment_reviewers(existing)
        existing_user_ids: set[int] = {
            reviewer_id
            for row in reviewer_rows
            if row.get("type") == "User"
            if isinstance((reviewer_id := row.get("id")), int) and not isinstance(reviewer_id, bool)
        }
        reviewer_ids = existing_user_ids | set(environment.required_reviewer_ids)
        prevent_self_review = self._environment_prevent_self_review(existing)
        if len(reviewer_ids) + sum(row.get("type") == "Team" for row in reviewer_rows) > 6:
            raise HubApplicationError(
                "deployment_environment_reviewers_conflict",
                "GitHub environment already has too many required reviewers",
                kind="conflict",
            )
        if (
            existing is None
            or reviewer_ids != existing_user_ids
            or (environment.name == "production" and not prevent_self_review)
        ):
            payload: dict[str, object] = {
                "wait_timer": self._environment_wait_timer(existing),
                "prevent_self_review": environment.name == "production" or prevent_self_review,
                "reviewers": [
                    *reviewer_rows,
                    *(
                        {"type": "User", "id": reviewer_id}
                        for reviewer_id in sorted(reviewer_ids - existing_user_ids)
                    ),
                ],
            }
            if existing is not None and isinstance(existing.get("deployment_branch_policy"), dict):
                payload["deployment_branch_policy"] = existing["deployment_branch_policy"]
            await self.client.request(
                credential,
                "PUT",
                environment_path,
                json=payload,
                expected={200},
            )

        if environment.name == "production":
            try:
                configured = self.client.response_object(
                    await self.client.request(credential, "GET", environment_path)
                )
            except HubApplicationError as error:
                if error.code != "provider_resource_not_found":
                    raise
                configured = None
            configured_reviewer_ids = {
                reviewer_id
                for row in self._environment_reviewers(configured)
                if row.get("type") == "User"
                if isinstance((reviewer_id := row.get("id")), int)
                and not isinstance(reviewer_id, bool)
            }
            if not set(environment.required_reviewer_ids).issubset(
                configured_reviewer_ids
            ) or not self._environment_prevent_self_review(configured):
                raise HubApplicationError(
                    "deployment_environment_protection_unavailable",
                    "GitHub did not persist required production reviewer or self-review protection",
                    kind="conflict",
                )

        public_key_response = self.client.response_object(
            await self.client.request(
                credential,
                "GET",
                f"{environment_path}/secrets/public-key",
            )
        )
        try:
            key_id = public_key_response["key_id"]
            public_key = public_key_response["key"]
            if not isinstance(key_id, str) or not key_id or not isinstance(public_key, str):
                raise ValueError
            public_key_bytes = base64.b64decode(public_key, validate=True)
            sealed_box = SealedBox(PublicKey(public_key_bytes))
        except (KeyError, TypeError, ValueError) as error:
            raise self.client.invalid_response() from error

        for secret in environment.secrets:
            encrypted_value = base64.b64encode(
                sealed_box.encrypt(secret.value.encode("utf-8"))
            ).decode("ascii")
            await self.client.request(
                credential,
                "PUT",
                f"{environment_path}/secrets/{quote(secret.name, safe='')}",
                json={"encrypted_value": encrypted_value, "key_id": key_id},
                expected={201, 204},
            )

    async def delete_deployment_environment_secret(
        self,
        credential: GitHubInstallation,
        repository: str,
        environment: str,
        secret_name: str,
    ) -> None:
        if (
            not isinstance(environment, str)
            or environment not in {"development", "production"}
            or not isinstance(secret_name, str)
            or not re.fullmatch(r"[A-Z][A-Z0-9_]{0,99}", secret_name)
        ):
            raise HubApplicationError(
                "deployment_secret_invalid",
                "GitHub deployment secret identity is invalid",
                kind="invalid",
            )
        owner, repository_name = self._repository_path(repository)
        path = (
            f"/repos/{quote(owner, safe='')}/{quote(repository_name, safe='')}"
            f"/environments/{quote(environment, safe='')}/secrets/{quote(secret_name, safe='')}"
        )
        await self.client.request(credential, "DELETE", path, expected={204, 404})

    @staticmethod
    def _repository_path(repository: str) -> tuple[str, str]:
        if not isinstance(repository, str):
            raise HubApplicationError(
                "provider_repository_invalid",
                "GitHub repository identity is invalid",
                kind="invalid",
            )
        parts = repository.split("/")
        if len(parts) != 2 or any(
            not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", part) for part in parts
        ):
            raise HubApplicationError(
                "provider_repository_invalid",
                "GitHub repository identity is invalid",
                kind="invalid",
            )
        return parts[0], parts[1]

    @staticmethod
    def _environment_reviewers(existing: dict[str, object] | None) -> list[dict[str, object]]:
        if existing is None:
            return []
        protection_rules = existing.get("protection_rules", [])
        if not isinstance(protection_rules, list):
            raise GitHubClient.invalid_response()
        reviewer_rule = next(
            (
                rule
                for rule in protection_rules
                if isinstance(rule, dict) and rule.get("type") == "required_reviewers"
            ),
            None,
        )
        reviewers = None if reviewer_rule is None else reviewer_rule.get("reviewers")
        if reviewers is None:
            return []
        if not isinstance(reviewers, list):
            raise GitHubClient.invalid_response()
        normalized: list[dict[str, object]] = []
        for reviewer in reviewers:
            if not isinstance(reviewer, dict) or not isinstance(reviewer.get("reviewer"), dict):
                raise GitHubClient.invalid_response()
            reviewer_type = reviewer.get("type")
            reviewer_id = reviewer["reviewer"].get("id")
            if (
                reviewer_type not in {"User", "Team"}
                or isinstance(reviewer_id, bool)
                or not isinstance(reviewer_id, int)
                or reviewer_id < 1
            ):
                raise GitHubClient.invalid_response()
            normalized.append({"type": reviewer_type, "id": reviewer_id})
        return normalized

    @staticmethod
    def _environment_prevent_self_review(existing: dict[str, object] | None) -> bool:
        if existing is None:
            return False
        protection_rules = existing.get("protection_rules", [])
        if not isinstance(protection_rules, list):
            raise GitHubClient.invalid_response()
        reviewer_rule = next(
            (
                rule
                for rule in protection_rules
                if isinstance(rule, dict) and rule.get("type") == "required_reviewers"
            ),
            None,
        )
        if reviewer_rule is None:
            return False
        prevent = reviewer_rule.get("prevent_self_review")
        if not isinstance(prevent, bool):
            raise GitHubClient.invalid_response()
        return prevent

    @staticmethod
    def _environment_wait_timer(existing: dict[str, object] | None) -> int:
        if existing is None:
            return 0
        protection_rules = existing.get("protection_rules", [])
        if not isinstance(protection_rules, list):
            raise GitHubClient.invalid_response()
        wait_rule = next(
            (
                rule
                for rule in protection_rules
                if isinstance(rule, dict) and rule.get("type") == "wait_timer"
            ),
            None,
        )
        wait_timer = 0 if wait_rule is None else wait_rule.get("wait_timer", 0)
        if (
            isinstance(wait_timer, bool)
            or not isinstance(wait_timer, int)
            or not 0 <= wait_timer <= 43_200
        ):
            raise GitHubClient.invalid_response()
        return wait_timer

    async def list_deployments(
        self,
        credential: GitHubInstallation,
        repository: str,
        *,
        offset: int | None = None,
        limit: int | None = None,
    ) -> tuple[GitHubDeployment, ...]:
        rows: list[GitHubDeployment] = []
        items = await self._list_items(
            credential,
            f"/repos/{repository}/deployments",
            offset=offset,
            limit=limit,
        )
        for item in items:
            deployment_id = self.client.identifier(item.get("id"))
            statuses = await self.client.request(
                credential,
                "GET",
                f"/repos/{repository}/deployments/{deployment_id}/statuses",
                params={"per_page": 1},
            )
            latest = statuses[0] if isinstance(statuses, list) and statuses else {}
            rows.append(self._deployment(item, latest if isinstance(latest, dict) else {}))
        return tuple(rows)

    async def get_deployment(
        self, credential: GitHubInstallation, repository: str, deployment_id: str
    ) -> GitHubDeployment:
        item = self.client.response_object(
            await self.client.request(
                credential, "GET", f"/repos/{repository}/deployments/{deployment_id}"
            )
        )
        statuses = await self.client.request(
            credential,
            "GET",
            f"/repos/{repository}/deployments/{deployment_id}/statuses",
            params={"per_page": 1},
        )
        latest = statuses[0] if isinstance(statuses, list) and statuses else {}
        return self._deployment(item, latest if isinstance(latest, dict) else {})

    @classmethod
    def _workflow(cls, row: dict[str, object]) -> GitHubWorkflow:
        return GitHubWorkflow(
            id=GitHubClient.identifier(row.get("id")),
            name=GitHubClient.string(row.get("name")),
            path=GitHubClient.string(row.get("path")),
            state=GitHubClient.string(row.get("state")),
            html_url=GitHubClient.https(row.get("html_url")),
        )

    @classmethod
    def _workflow_run(cls, row: dict[str, object]) -> GitHubWorkflowRun:
        display_title = GitHubClient.optional_string(row.get("display_title"))
        operation_id = None
        build_id = None
        deployment_id = None
        if display_title is not None:
            match = _DEVELOPERS_HUB_BUILD_TITLE.fullmatch(display_title)
            if match is not None:
                try:
                    operation_id, build_id = (UUID(value) for value in match.groups())
                except ValueError:
                    pass
            else:
                match = _DEVELOPERS_HUB_DEPLOYMENT_TITLE.fullmatch(display_title)
                if match is not None:
                    try:
                        operation_id, deployment_id = (UUID(value) for value in match.groups())
                    except ValueError:
                        pass
        return GitHubWorkflowRun(
            id=GitHubClient.identifier(row.get("id")),
            workflow_id=GitHubClient.identifier(row.get("workflow_id")),
            workflow_name=GitHubClient.string(row.get("name")),
            display_title=display_title,
            operation_id=operation_id,
            build_id=build_id,
            deployment_id=deployment_id,
            status=GitHubClient.string(row.get("status")),
            conclusion=GitHubClient.optional_string(row.get("conclusion")),
            event=GitHubClient.string(row.get("event")),
            branch=GitHubClient.string(row.get("head_branch")),
            commit_sha=GitHubClient.string(row.get("head_sha")),
            web_url=GitHubClient.https(row.get("html_url")),
            created_at=GitHubClient.datetime(row.get("created_at")),
            updated_at=GitHubClient.datetime(row.get("updated_at")),
        )

    @classmethod
    def _deployment(cls, row: dict[str, object], latest: dict[str, object]) -> GitHubDeployment:
        created_at = GitHubClient.datetime(row.get("created_at"))
        developers_hub = None
        customer_deployment = None
        payload = row.get("payload")
        if isinstance(payload, dict) and "developers_hub" in payload:
            raw_reference = payload["developers_hub"]
            if not isinstance(raw_reference, dict):
                raise GitHubClient.invalid_response()
            try:
                if "deployment_id" in raw_reference:
                    customer_deployment = GitHubExternalDeploymentReference(
                        operation_id=UUID(
                            GitHubClient.required_string(raw_reference.get("operation_id"))
                        ),
                        deployment_id=UUID(
                            GitHubClient.required_string(raw_reference.get("deployment_id"))
                        ),
                        build_id=UUID(GitHubClient.required_string(raw_reference.get("build_id"))),
                        workflow_run_id=GitHubClient.optional_string(
                            raw_reference.get("workflow_run_id")
                        ),
                        environment_id=UUID(
                            GitHubClient.required_string(raw_reference.get("environment_id"))
                        ),
                        image_digest=GitHubClient.required_string(
                            raw_reference.get("image_digest")
                        ),
                        endpoint_url=GitHubClient.required_string(
                            raw_reference.get("endpoint_url")
                        ),
                        source_commit_sha=GitHubClient.required_string(
                            raw_reference.get("source_commit_sha")
                        ),
                        configuration_digest=GitHubClient.required_string(
                            raw_reference.get("configuration_digest")
                        ),
                        configuration_commit_sha=GitHubClient.required_string(
                            raw_reference.get("configuration_commit_sha")
                        ),
                    )
                else:
                    developers_hub = GitHubDeploymentReference(
                        operation_id=UUID(
                            GitHubClient.required_string(raw_reference.get("operation_id"))
                        ),
                        build_id=UUID(GitHubClient.required_string(raw_reference.get("build_id"))),
                        workflow_run_id=GitHubClient.optional_string(
                            raw_reference.get("workflow_run_id")
                        ),
                        source_commit_sha=GitHubClient.required_string(
                            raw_reference.get("source_commit_sha")
                        ),
                        configuration_digest=GitHubClient.required_string(
                            raw_reference.get("configuration_digest")
                        ),
                        configuration_commit_sha=GitHubClient.optional_string(
                            raw_reference.get("configuration_commit_sha")
                        ),
                        image_digest=GitHubClient.optional_string(
                            raw_reference.get("image_digest")
                        ),
                    )
            except ValueError as error:
                raise GitHubClient.invalid_response() from error
        return GitHubDeployment(
            id=GitHubClient.identifier(row.get("id")),
            environment=GitHubClient.required_string(row.get("environment")),
            state=GitHubClient.required_string(latest.get("state"))
            if latest.get("state")
            else "queued",
            ref=GitHubClient.string(row.get("ref")),
            commit_sha=GitHubClient.string(row.get("sha")),
            web_url=GitHubClient.optional_https(latest.get("target_url")),
            created_at=created_at,
            updated_at=GitHubClient.datetime(latest.get("created_at"))
            if latest.get("created_at")
            else created_at,
            developers_hub=developers_hub,
            customer_deployment=customer_deployment,
        )
