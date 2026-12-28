"""GitHub Actions workflow and run queries."""

import re
from io import BytesIO
from uuid import UUID
from zipfile import BadZipFile, ZipFile

from hub.application.interfaces.delivery import GitHubWorkflow, GitHubWorkflowRun
from hub.application.interfaces.source_control import GitHubInstallation
from hub.application.shared.errors import HubApplicationError
from hub.infra.github.client import GitHubClient

_DEVELOPERS_HUB_BUILD_TITLE = re.compile(
    r"Developers-Hub build ([0-9a-fA-F-]{36}) ([0-9a-fA-F-]{36})\Z"
)
_DEVELOPERS_HUB_DEPLOYMENT_TITLE = re.compile(
    r"Developers-Hub deploy ([0-9a-fA-F-]{36}) ([0-9a-fA-F-]{36})\Z"
)


class GitHubWorkflows:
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

    async def get_workflow_logs(
        self, credential: GitHubInstallation, repository: str, run_id: str
    ) -> tuple[tuple[str, str], ...]:
        client, headers = await self.client.authenticated_client(credential, follow_redirects=True)
        chunks: list[bytes] = []
        size = 0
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
