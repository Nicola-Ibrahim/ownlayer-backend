"""GitHub Actions workflow execution and observation for builds."""

import re
from uuid import UUID

from worker.jobs.source_control.contracts import GitHubInstallation
from worker.providers.github.client import GitHubClient
from worker.providers.github.contracts import GitHubWorkflow, GitHubWorkflowRun

_DEVELOPERS_HUB_BUILD_TITLE = re.compile(
    r"Developers-Hub build ([0-9a-fA-F-]{36}) ([0-9a-fA-F-]{36})\Z"
)
_DEVELOPERS_HUB_DEPLOYMENT_TITLE = re.compile(
    r"Developers-Hub deploy ([0-9a-fA-F-]{36}) ([0-9a-fA-F-]{36})\Z"
)


class GitHubBuilds:
    def __init__(self, client: GitHubClient) -> None:
        self.client = client

    async def list_workflows(
        self,
        credential: GitHubInstallation,
        repository: str,
        *,
        offset: int | None = None,
        limit: int | None = None,
    ) -> tuple[GitHubWorkflow, ...]:
        rows = await self.client.list_items(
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
        rows = await self.client.list_items(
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

    async def cancel_workflow(
        self, credential: GitHubInstallation, repository: str, run_id: str
    ) -> None:
        await self.client.request(
            credential,
            "POST",
            f"/repos/{repository}/actions/runs/{run_id}/cancel",
            expected={202},
        )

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
