"""GitHub deployment information queries."""

from uuid import UUID

from hub.application.interfaces.delivery import (
    GitHubDeployment,
    GitHubDeploymentReference,
    GitHubExternalDeploymentReference,
)
from hub.application.interfaces.source_control import GitHubInstallation
from hub.infra.github.client import GitHubClient


class GitHubDeployments:
    def __init__(self, client: GitHubClient) -> None:
        self.client = client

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
