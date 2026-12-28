"""GitHub deployment records and protected environment configuration."""

import base64
import re
from urllib.parse import quote
from uuid import UUID

from nacl.public import PublicKey, SealedBox

from hub.application.shared.errors import HubApplicationError
from worker.jobs.source_control.contracts import GitHubInstallation
from worker.providers.github.client import GitHubClient
from worker.providers.github.contracts import (
    GitHubDeployment,
    GitHubDeploymentEnvironment,
    GitHubDeploymentReference,
    GitHubExternalDeploymentReference,
)


class GitHubDeployments:
    def __init__(self, client: GitHubClient) -> None:
        self.client = client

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
        items = await self.client.list_items(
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
