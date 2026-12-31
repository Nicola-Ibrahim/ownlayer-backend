import asyncio
import json
from uuid import uuid4

import httpx
from pydantic import SecretStr

from ownlayer_contracts.delivery import ImageBuildExecutionContextRequest
from worker.jobs.builds.context import BackendImageBuildExecutionContextReader
from worker.jobs.deployments.context import BackendPreviewCleanupExecution
from worker.jobs.source_control.context import BackendGitHubExecutionContextReader


def test_github_execution_context_reader_uses_private_backend_contract(monkeypatch):
    project_id, repository_id, environment_id = uuid4(), uuid4(), uuid4()
    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(
            200,
            json={
                "slug": "customer/api",
                "default_branch": "main",
                "installation_id": 456,
                "environment": {
                    "environment_id": str(environment_id),
                    "name": "production",
                    "domain": "app.example.com",
                },
                "configuration_commit_sha": "a" * 40,
            },
        )

    transport = httpx.MockTransport(respond)
    client_type = httpx.AsyncClient
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kwargs: client_type(transport=transport, **kwargs),
    )
    reader = BackendGitHubExecutionContextReader("https://backend", SecretStr("x" * 32))

    context = asyncio.run(
        reader.deployment(
            project_id=project_id,
            repository_id=repository_id,
            environment_id=environment_id,
        )
    )

    assert context.slug == "customer/api"
    assert context.environment.id == environment_id
    assert context.environment.name == "production"
    assert context.configuration_commit_sha == "a" * 40
    assert requests[0].url.path == "/internal/source-control/github/deployment-context"
    assert requests[0].headers["authorization"] == "Bearer " + "x" * 32
    assert json.loads(requests[0].content) == {
        "project_id": str(project_id),
        "repository_id": str(repository_id),
        "environment_id": str(environment_id),
    }


def test_preview_cleanup_context_reader_returns_validated_backend_candidates(monkeypatch):
    project_id, environment_id = uuid4(), uuid4()
    transport = httpx.MockTransport(
        lambda _request: httpx.Response(
            200,
            json={
                "items": [
                    {
                        "environment_id": str(environment_id),
                        "project_id": str(project_id),
                        "pull_request_number": 12,
                        "repository_slug": "customer/api",
                        "installation_id": 456,
                    }
                ]
            },
        )
    )
    client_type = httpx.AsyncClient
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kwargs: client_type(transport=transport, **kwargs),
    )
    reader = BackendPreviewCleanupExecution("https://backend", SecretStr("y" * 32))

    candidates = asyncio.run(reader.list_candidates(after=None, limit=20))

    assert len(candidates) == 1
    assert candidates[0].environment_id == environment_id
    assert candidates[0].project_id == project_id
    assert candidates[0].installation.installation_id == 456
    assert candidates[0].repository_slug == "customer/api"


def test_image_build_context_reader_uses_authenticated_private_backend_api(monkeypatch):
    build_id, project_id, repository_id = uuid4(), uuid4(), uuid4()
    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(
            200,
            json={
                "build_id": str(build_id),
                "project_id": str(project_id),
                "repository_id": str(repository_id),
                "generation": 2,
                "version": 5,
                "attempt": 1,
                "source_commit_sha": "a" * 40,
                "configuration_digest": "b" * 64,
                "architecture": "linux_amd64",
                "dockerfile_path": "Dockerfile",
                "build_context": ".",
                "target_id": "builder",
                "execution_strategy": "hub_managed",
                "service_id": None,
                "service_configuration_revision": None,
                "service_name": None,
            },
        )

    transport = httpx.MockTransport(respond)
    client_type = httpx.AsyncClient
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kwargs: client_type(transport=transport, **kwargs),
    )
    reader = BackendImageBuildExecutionContextReader("https://backend", SecretStr("z" * 32))

    context = asyncio.run(
        reader.load(ImageBuildExecutionContextRequest(build_id=build_id, generation=2))
    )

    assert context.project_id == project_id
    assert context.source_commit_sha == "a" * 40
    assert requests[0].url.path == "/internal/delivery/builds/context"
    assert requests[0].headers["authorization"] == "Bearer " + "z" * 32
    assert json.loads(requests[0].content) == {"build_id": str(build_id), "generation": 2}
