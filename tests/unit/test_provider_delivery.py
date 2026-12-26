import asyncio
import base64
import json
from datetime import UTC, datetime, timedelta
from io import BytesIO
from stat import S_IFLNK
from uuid import uuid4
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

import httpx
import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from nacl.public import PrivateKey, SealedBox

from hub.application.delivery.workflows.execution import (
    TriggerWorkflowCommand,
    TriggerWorkflowHandler,
)
from hub.application.interfaces.delivery import (
    GitHubBranch,
    GitHubCommit,
    GitHubPullRequest,
)
from hub.application.interfaces.source_control import (
    GitHubDeploymentEnvironment,
    GitHubEnvironmentSecret,
    GitHubInstallation,
    GitHubInstallationAccount,
    GitHubRepository,
    RepositoryProviderAccess,
    RepositoryProviderContext,
    SourceArchiveContent,
    WorkflowActionRequestAttempt,
)
from hub.application.shared.errors import HubApplicationError
from hub.application.source_control.repositories.pull_requests import (
    GetPullRequestHandler,
    GetPullRequestQuery,
    ListPullRequestsHandler,
    ListPullRequestsQuery,
)
from hub.application.source_control.repositories.queries import (
    ListBranchesHandler,
    ListBranchesQuery,
)
from hub.application.source_control.source.resolve_revision import (
    ResolveSourceRevisionHandler,
    ResolveSourceRevisionQuery,
)
from hub.domain.delivery.source_revision import SourceRevision
from hub.domain.source_control.connection import SourceControlConnection, SourceControlProvider
from hub.domain.source_control.repository import ConnectedRepository, RepositorySlug
from hub.infra.source_control.github.authorization import GitHubAuthorization
from hub.infra.source_control.github.client import GitHubClient
from hub.infra.source_control.github.configuration import GitHubConfiguration
from hub.infra.source_control.github.delivery import GitHubDelivery
from hub.infra.source_control.github.repositories import GitHubRepositories
from hub.infra.source_control.github.source import GitHubSource
from identity.contracts import AuthenticatedPrincipal


class IntegrationStoreFake:
    async def get_repository_state(self, *, project_id, repository_id):
        self.scope = (project_id, repository_id)
        self.connector_id = uuid4()
        return ConnectedRepository(
            id=repository_id,
            project_id=project_id,
            connection_id=self.connector_id,
            provider=SourceControlProvider.GITHUB,
            provider_repository_id="123",
            slug=RepositorySlug("owner/repository"),
            web_url="https://github.com/owner/repository",
            default_branch="main",
        )

    async def get_source_control_connection(self, *, project_id, connector_id):
        return SourceControlConnection(
            connector_id,
            project_id,
            SourceControlProvider.GITHUB,
            "owner",
            uuid4(),
            installation_id=456,
            account_id=789,
            github_user_id=987654,
            github_user_login="octocat",
        )

    async def get_installation(self, *, project_id, connector_id):
        return GitHubInstallation(installation_id=456)

    async def get_repository_provider_context(self, *, project_id, repository_id):
        self.scope = (project_id, repository_id)
        return RepositoryProviderContext(
            repository_slug="owner/repository",
            repository_connected=True,
            connector_connected=True,
            installation_id=456,
        )


def test_github_app_installation_exchange_signs_jwt_and_caches_short_lived_token(monkeypatch):
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = private_key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    client = GitHubClient("https://api.github.test", app_id="123", app_private_key=pem)
    adapter = GitHubAuthorization(client)
    requests = []
    expires_at = (datetime.now(UTC) + timedelta(minutes=45)).isoformat()

    def handle(request):
        requests.append(request)
        if request.url.path == "/app/installations/456":
            return httpx.Response(
                200,
                json={"account": {"id": 789, "login": "example-org", "type": "Organization"}},
                request=request,
            )
        return httpx.Response(
            201, json={"token": "short-lived", "expires_at": expires_at}, request=request
        )

    real_client = httpx.AsyncClient
    transport = httpx.MockTransport(handle)

    def client_factory(*args, **kwargs):
        return real_client(*args, **kwargs, transport=transport)

    monkeypatch.setattr("hub.infra.source_control.github.client.httpx.AsyncClient", client_factory)

    installation = asyncio.run(adapter.verify_installation(456))
    assert installation.login == "example-org"
    assert installation.account_id == 789
    assert asyncio.run(client._installation_access_token(456)) == "short-lived"
    assert asyncio.run(client._installation_access_token(456)) == "short-lived"
    assert [request.method for request in requests] == ["GET", "POST"]

    jwt = requests[0].headers["Authorization"].removeprefix("Bearer ")
    encoded_header, encoded_claims, encoded_signature = jwt.split(".")
    signing_input = f"{encoded_header}.{encoded_claims}".encode("ascii")
    signature = base64.urlsafe_b64decode(encoded_signature + "=" * (-len(encoded_signature) % 4))
    private_key.public_key().verify(signature, signing_input, padding.PKCS1v15(), hashes.SHA256())
    claims = json.loads(base64.urlsafe_b64decode(encoded_claims + "=" * (-len(encoded_claims) % 4)))
    assert claims["iss"] == "123"
    assert claims["exp"] - claims["iat"] == 540


def test_github_app_authentication_fails_closed_when_runtime_configuration_is_incomplete():
    with pytest.raises(ValueError, match="configured together"):
        GitHubClient(app_id="123")
    client = GitHubClient()
    adapter = GitHubAuthorization(client)
    with pytest.raises(HubApplicationError) as failure:
        asyncio.run(adapter.verify_installation(456))
    assert failure.value.code == "github_app_not_configured"


def test_github_app_lists_only_repositories_available_to_its_installation(monkeypatch):
    requested = []

    def handle(request):
        requested.append(request)
        return httpx.Response(
            200,
            json={
                "total_count": 1,
                "repositories": [
                    {
                        "id": 987,
                        "full_name": "example-org/private-service",
                        "html_url": "https://github.com/example-org/private-service",
                        "default_branch": "main",
                        "private": True,
                    }
                ],
            },
            request=request,
        )

    transport = httpx.MockTransport(handle)
    real_client = httpx.AsyncClient

    def client_factory(*args, **kwargs):
        return real_client(*args, **kwargs, transport=transport)

    monkeypatch.setattr("hub.infra.source_control.github.client.httpx.AsyncClient", client_factory)
    client = GitHubClient()
    authorization = GitHubAuthorization(client)
    repository_provider = GitHubRepositories(client, authorization)

    # Stub only the installation-token exchange; it is independently tested above.
    async def installation_token(_installation_id):
        return "installation-token"

    monkeypatch.setattr(client, "_installation_access_token", installation_token)

    repositories = asyncio.run(
        repository_provider.list_repositories(GitHubInstallation(installation_id=456))
    )

    assert len(repositories) == 1
    assert repositories[0].slug == "example-org/private-service"
    assert requested[0].url.path == "/installation/repositories"
    assert requested[0].headers["Authorization"] == "Bearer installation-token"


def test_github_private_repository_creation_requests_private_authenticated_user_repo(monkeypatch):
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = private_key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    requested = []
    expires_at = (datetime.now(UTC) + timedelta(minutes=45)).isoformat()

    def handle(request):
        requested.append(request)
        if request.url.path == "/app/installations/456":
            return httpx.Response(
                200,
                json={
                    "account": {"id": 789, "login": "customer", "type": "User"},
                    "suspended_at": None,
                },
                request=request,
            )
        if request.url.path == "/app/installations/456/access_tokens":
            return httpx.Response(
                201,
                json={"token": "installation-token", "expires_at": expires_at},
                request=request,
            )
        return httpx.Response(
            201,
            json={
                "id": 1234,
                "full_name": "customer/api",
                "html_url": "https://github.com/customer/api",
                "default_branch": "main",
                "private": True,
            },
            request=request,
        )

    transport = httpx.MockTransport(handle)
    real_client = httpx.AsyncClient

    def client_factory(*args, **kwargs):
        return real_client(*args, **kwargs, transport=transport)

    monkeypatch.setattr("hub.infra.source_control.github.client.httpx.AsyncClient", client_factory)
    client = GitHubClient("https://api.github.test", app_id="123", app_private_key=pem)
    authorization = GitHubAuthorization(client)
    repository_provider = GitHubRepositories(client, authorization)
    repository = asyncio.run(
        repository_provider.create_private_repository(
            GitHubInstallation(installation_id=456),
            "customer",
            "api",
            "API service",
        )
    )

    assert repository.private is True
    assert repository.provider_repository_id == "1234"
    creation = requested[-1]
    assert creation.method == "POST"
    assert creation.url.path == "/user/repos"
    assert json.loads(creation.read()) == {
        "name": "api",
        "private": True,
        "description": "API service",
    }
    assert creation.headers["Authorization"] == "Bearer installation-token"


def test_github_app_installation_creates_repository_in_its_organization(monkeypatch):
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = private_key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    requests = []
    expires_at = (datetime.now(UTC) + timedelta(minutes=45)).isoformat()

    def handle(request):
        requests.append(request)
        if request.url.path == "/app/installations/456":
            return httpx.Response(
                200,
                json={
                    "account": {"id": 789, "login": "example-org", "type": "Organization"},
                    "suspended_at": None,
                },
                request=request,
            )
        if request.url.path == "/app/installations/456/access_tokens":
            return httpx.Response(
                201,
                json={"token": "short-lived", "expires_at": expires_at},
                request=request,
            )
        if request.url.path == "/orgs/example-org/repos":
            return httpx.Response(
                201,
                json={
                    "id": 1234,
                    "full_name": "example-org/api",
                    "html_url": "https://github.com/example-org/api",
                    "default_branch": "main",
                    "private": True,
                },
                request=request,
            )
        return httpx.Response(404, request=request)

    real_client = httpx.AsyncClient
    transport = httpx.MockTransport(handle)

    def client_factory(*args, **kwargs):
        return real_client(*args, **kwargs, transport=transport)

    monkeypatch.setattr("hub.infra.source_control.github.client.httpx.AsyncClient", client_factory)
    client = GitHubClient("https://api.github.test", app_id="123", app_private_key=pem)
    authorization = GitHubAuthorization(client)
    adapter = GitHubRepositories(client, authorization)

    repository = asyncio.run(
        adapter.create_private_repository(
            GitHubInstallation(installation_id=456),
            "example-org",
            "api",
            "API service",
        )
    )

    assert repository.slug == "example-org/api"
    assert [request.url.path for request in requests] == [
        "/app/installations/456",
        "/app/installations/456/access_tokens",
        "/orgs/example-org/repos",
    ]


def test_github_source_import_creates_private_repository_and_commits_archive_once(monkeypatch):
    from uuid import uuid4

    client = GitHubClient()
    authorization = GitHubAuthorization(client)
    adapter = GitHubRepositories(client, authorization)
    credential = GitHubInstallation(installation_id=456)
    import_id = uuid4()
    archive_sha256 = "a" * 64
    requested = []

    async def list_repositories(_credential):
        return ()

    async def request(_credential, method, path, *, params=None, json=None, expected=None):
        requested.append((method, path, json))
        if path == "/user/repos":
            return {
                "id": 123,
                "full_name": "customer/sample",
                "html_url": "https://github.com/customer/sample",
                "default_branch": "main",
                "private": True,
                "description": json["description"],
            }
        if path.endswith("/contents/.developers-hub/source-import.json"):
            raise HubApplicationError(
                "provider_resource_not_found", "GitHub resource was not found", kind="not_found"
            )
        if path.endswith("/branches/main"):
            raise HubApplicationError(
                "provider_resource_not_found", "GitHub resource was not found", kind="not_found"
            )
        if path.endswith("/git/blobs"):
            return {"sha": "b" * 40}
        if path.endswith("/git/trees"):
            assert len(json["tree"]) == 2
            return {"sha": "c" * 40}
        if path.endswith("/git/commits"):
            assert json["parents"] == []
            return {"sha": "d" * 40}
        return {}

    monkeypatch.setattr(adapter, "list_repositories", list_repositories)

    async def verify_installation(_installation_id):
        return GitHubInstallationAccount(456, 789, "customer", False, "User")

    monkeypatch.setattr(authorization, "verify_installation", verify_installation)
    monkeypatch.setattr(adapter.client, "request", request)

    repository = asyncio.run(
        adapter.import_private_repository(
            credential,
            account="customer",
            name="sample",
            description="Imported sample",
            import_id=import_id,
            archive_sha256=archive_sha256,
            files=(SourceArchiveContent("main.py", b"print('safe')"),),
        )
    )

    assert repository.private
    assert repository.slug == "customer/sample"
    assert [method for method, _, _ in requested].count("POST") == 6
    assert requested[-1][0:2] == ("PATCH", "/repos/customer/sample")
    create_payload = requested[0][2]
    assert create_payload["private"] is True
    assert create_payload["auto_init"] is False
    assert f"{import_id}:{archive_sha256}" in create_payload["description"]


def test_github_source_import_retry_recovers_only_matching_import_marker(monkeypatch):
    from uuid import uuid4

    client = GitHubClient()
    authorization = GitHubAuthorization(client)
    adapter = GitHubRepositories(client, authorization)
    import_id = uuid4()
    archive_sha256 = "a" * 64
    repository = GitHubRepository(
        provider_repository_id="123",
        slug="customer/sample",
        web_url="https://github.com/customer/sample",
        default_branch="main",
        private=True,
        description=f"[developers-hub-import:{import_id}:{archive_sha256}]",
    )
    requested = []

    async def list_repositories(_credential):
        return (repository,)

    async def request(_credential, method, path, **_kwargs):
        requested.append((method, path))
        return {
            "content": base64.b64encode(
                json.dumps({"import_id": str(import_id), "archive_sha256": archive_sha256}).encode()
            ).decode(),
            "encoding": "base64",
        }

    monkeypatch.setattr(adapter, "list_repositories", list_repositories)
    monkeypatch.setattr(adapter.client, "request", request)

    imported = asyncio.run(
        adapter.import_private_repository(
            GitHubInstallation(installation_id=456),
            account="customer",
            name="sample",
            description=None,
            import_id=import_id,
            archive_sha256=archive_sha256,
            files=(SourceArchiveContent("main.py", b"print('safe')"),),
        )
    )

    assert imported == repository
    assert requested == [
        ("GET", "/repos/customer/sample/contents/.developers-hub/source-import.json")
    ]


def test_github_installation_repository_discovery_reads_beyond_the_first_page(monkeypatch):
    requested_pages = []

    def handle(request):
        page = int(request.url.params["page"])
        requested_pages.append(page)
        start = (page - 1) * 100
        count = 100 if page == 1 else 1
        repositories = [
            {
                "id": index + 1,
                "full_name": f"example-org/service-{index}",
                "html_url": f"https://github.com/example-org/service-{index}",
                "default_branch": "main",
                "private": True,
            }
            for index in range(start, start + count)
        ]
        return httpx.Response(
            200,
            json={"total_count": 101, "repositories": repositories},
            request=request,
        )

    transport = httpx.MockTransport(handle)
    real_client = httpx.AsyncClient

    def client_factory(*args, **kwargs):
        return real_client(*args, **kwargs, transport=transport)

    monkeypatch.setattr("hub.infra.source_control.github.client.httpx.AsyncClient", client_factory)
    client = GitHubClient()
    authorization = GitHubAuthorization(client)
    adapter = GitHubRepositories(client, authorization)

    async def installation_token(_installation_id):
        return "installation-token"

    monkeypatch.setattr(client, "_installation_access_token", installation_token)

    repositories = asyncio.run(adapter.list_repositories(GitHubInstallation(installation_id=456)))

    assert len(repositories) == 101
    assert requested_pages == [1, 2]


def test_github_installation_repository_discovery_reads_only_cursor_pages(monkeypatch):
    requested_pages = []

    def handle(request):
        page = int(request.url.params["page"])
        requested_pages.append(page)
        start = (page - 1) * 100
        return httpx.Response(
            200,
            json={
                "total_count": 300,
                "repositories": [
                    {
                        "id": index + 1,
                        "full_name": f"example-org/service-{index}",
                        "html_url": f"https://github.com/example-org/service-{index}",
                        "default_branch": "main",
                        "private": True,
                    }
                    for index in range(start, start + 100)
                ],
            },
            request=request,
        )

    transport = httpx.MockTransport(handle)
    real_client = httpx.AsyncClient

    def client_factory(*args, **kwargs):
        return real_client(*args, **kwargs, transport=transport)

    monkeypatch.setattr("hub.infra.source_control.github.client.httpx.AsyncClient", client_factory)
    client = GitHubClient()
    adapter = GitHubRepositories(client, GitHubAuthorization(client))

    async def installation_token(_installation_id):
        return "installation-token"

    monkeypatch.setattr(client, "_installation_access_token", installation_token)
    repositories = asyncio.run(
        adapter.list_repositories(GitHubInstallation(installation_id=456), offset=99, limit=3)
    )

    assert [repository.provider_repository_id for repository in repositories] == [
        "100",
        "101",
        "102",
    ]
    assert requested_pages == [1, 2]


def test_github_repository_discovery_rejects_malformed_entries_instead_of_returning_partial_data(
    monkeypatch,
):
    valid_repository = {
        "id": 987,
        "full_name": "example-org/private-service",
        "html_url": "https://github.com/example-org/private-service",
        "default_branch": "main",
        "private": True,
    }

    def handle(request):
        return httpx.Response(
            200, json=[valid_repository, {**valid_repository, "id": True}], request=request
        )

    transport = httpx.MockTransport(handle)
    real_client = httpx.AsyncClient

    def client_factory(*args, **kwargs):
        return real_client(*args, **kwargs, transport=transport)

    monkeypatch.setattr("hub.infra.source_control.github.client.httpx.AsyncClient", client_factory)
    client = GitHubClient()
    authorization = GitHubAuthorization(client)
    repository_provider = GitHubRepositories(client, authorization)

    async def installation_token(_installation_id):
        return "installation-token"

    monkeypatch.setattr(client, "_installation_access_token", installation_token)

    with pytest.raises(HubApplicationError) as failure:
        asyncio.run(repository_provider.list_repositories(GitHubInstallation(installation_id=456)))

    assert failure.value.code == "provider_response_invalid"


def test_github_delivery_models_are_parsed_inside_infrastructure_provider():
    now = "2026-01-02T03:04:00Z"
    operation_id, build_id = uuid4(), uuid4()
    run = GitHubDelivery._workflow_run(
        {
            "id": 5,
            "workflow_id": 4,
            "name": "CI",
            "display_title": f"Developers-Hub build {operation_id} {build_id}",
            "status": "completed",
            "conclusion": "success",
            "event": "push",
            "head_branch": "main",
            "head_sha": "abc123",
            "html_url": "https://github.com/o/r/actions/runs/5",
            "created_at": now,
            "updated_at": now,
        }
    )
    assert run.operation_id == operation_id
    assert run.build_id == build_id
    deployment = GitHubDelivery._deployment(
        {
            "id": 6,
            "environment": "production",
            "ref": "main",
            "sha": "abc123",
            "created_at": now,
            "payload": {
                "developers_hub": {
                    "operation_id": str(operation_id),
                    "build_id": str(build_id),
                    "workflow_run_id": "5",
                    "source_commit_sha": "a" * 40,
                    "configuration_digest": "b" * 64,
                    "configuration_commit_sha": "c" * 40,
                    "image_digest": "sha256:" + "c" * 64,
                }
            },
        },
        {
            "state": "success",
            "created_at": now,
            "target_url": "https://example.test",
        },
    )

    assert run.id == "5" and run.status == "completed" and run.conclusion == "success"
    assert deployment.id == "6" and deployment.environment == "production"
    assert deployment.developers_hub is not None
    assert deployment.developers_hub.operation_id == operation_id
    assert deployment.developers_hub.build_id == build_id
    assert deployment.developers_hub.workflow_run_id == "5"
    assert deployment.developers_hub.image_digest == "sha256:" + "c" * 64
    assert run.web_url != deployment.web_url


def test_github_deployment_rejects_malformed_developers_hub_reference():
    with pytest.raises(HubApplicationError):
        GitHubDelivery._deployment(
            {
                "id": 6,
                "environment": "production",
                "ref": "main",
                "sha": "a" * 40,
                "created_at": "2026-01-02T03:04:00Z",
                "payload": {"developers_hub": {"operation_id": "invalid"}},
            },
            {},
        )


def test_github_deployment_keeps_failed_build_reference_without_an_image_digest():
    operation_id = uuid4()
    build_id = uuid4()
    deployment = GitHubDelivery._deployment(
        {
            "id": 7,
            "environment": "developers-hub-build",
            "ref": "a" * 40,
            "sha": "a" * 40,
            "payload": {
                "developers_hub": {
                    "operation_id": str(operation_id),
                    "build_id": str(build_id),
                    "source_commit_sha": "a" * 40,
                    "configuration_digest": "b" * 64,
                    "configuration_commit_sha": "c" * 40,
                }
            },
            "created_at": datetime.now(UTC).isoformat(),
        },
        {"state": "failure", "created_at": datetime.now(UTC).isoformat()},
    )

    assert deployment.state == "failure"
    assert deployment.developers_hub is not None
    assert deployment.developers_hub.operation_id == operation_id
    assert deployment.developers_hub.build_id == build_id
    assert deployment.developers_hub.image_digest is None


def test_github_delivery_parses_customer_deployment_run_and_outcome_correlation():
    operation_id, deployment_id, build_id, environment_id = (uuid4() for _ in range(4))
    now = datetime.now(UTC).isoformat()
    run = GitHubDelivery._workflow_run(
        {
            "id": 800,
            "workflow_id": 4,
            "name": "Developers-Hub deploy",
            "display_title": f"Developers-Hub deploy {operation_id} {deployment_id}",
            "status": "completed",
            "conclusion": "success",
            "event": "workflow_dispatch",
            "head_branch": "main",
            "head_sha": "d" * 40,
            "html_url": "https://github.com/o/r/actions/runs/800",
            "created_at": now,
            "updated_at": now,
        }
    )
    deployment = GitHubDelivery._deployment(
        {
            "id": 801,
            "environment": "developers-hub-deployment",
            "ref": "a" * 40,
            "sha": "a" * 40,
            "created_at": now,
            "payload": {
                "developers_hub": {
                    "operation_id": str(operation_id),
                    "deployment_id": str(deployment_id),
                    "build_id": str(build_id),
                    "workflow_run_id": "800",
                    "environment_id": str(environment_id),
                    "image_digest": "sha256:" + "e" * 64,
                    "endpoint_url": "https://api.example.com",
                    "source_commit_sha": "a" * 40,
                    "configuration_digest": "b" * 64,
                    "configuration_commit_sha": "c" * 40,
                }
            },
        },
        {"state": "success", "created_at": now},
    )

    assert run.operation_id == operation_id
    assert run.deployment_id == deployment_id
    assert run.build_id is None
    assert deployment.customer_deployment is not None
    assert deployment.customer_deployment.deployment_id == deployment_id
    assert deployment.customer_deployment.environment_id == environment_id
    assert deployment.customer_deployment.configuration_commit_sha == "c" * 40


def test_github_provider_rejects_malformed_workflow_run_identifiers():
    with pytest.raises(HubApplicationError):
        GitHubDelivery._workflow_run({"id": "5/../../admin"})


def test_github_workflow_run_ignores_untrusted_or_malformed_correlation_titles():
    run = GitHubDelivery._workflow_run(
        {
            "id": 5,
            "workflow_id": 4,
            "name": "CI",
            "display_title": "Developers-Hub build not-a-uuid also-not-a-uuid",
            "status": "completed",
            "conclusion": "success",
            "event": "workflow_dispatch",
            "head_branch": "main",
            "head_sha": "a" * 40,
            "html_url": "https://github.com/o/r/actions/runs/5",
            "created_at": "2026-01-02T03:04:00Z",
            "updated_at": "2026-01-02T03:04:00Z",
        }
    )

    assert run.operation_id is None
    assert run.build_id is None


def test_github_pull_request_parser_requires_exact_commit_sha():
    now = "2026-01-02T03:04:00Z"
    row = {
        "number": 17,
        "title": "Add feature",
        "state": "open",
        "head": {"ref": "feature/one", "sha": "a" * 40},
        "html_url": "https://github.com/o/r/pull/17",
        "created_at": now,
        "updated_at": now,
    }
    pull_request = GitHubClient.pull_request(row)
    assert pull_request.number == 17
    assert pull_request.head_commit_sha == "a" * 40

    row["state"] = "closed"
    assert GitHubClient.pull_request(row).state == "closed"

    row["head"] = {"ref": "feature/one", "sha": "main"}
    with pytest.raises(HubApplicationError):
        GitHubClient.pull_request(row)


def test_github_configuration_pull_request_adds_files_only_when_paths_are_new(monkeypatch):
    client = GitHubClient()
    adapter = GitHubConfiguration(client)
    requests = []
    base_sha, base_tree_sha = "a" * 40, "b" * 40
    commit_sha, generated_tree_sha, blob_sha = "c" * 40, "d" * 40, "e" * 40

    async def request(credential, method, path, *, params=None, json=None, expected=None):
        requests.append((method, path, params, json))
        if path.endswith("/git/ref/heads/main"):
            return {"object": {"sha": base_sha}}
        if path.endswith(f"/git/commits/{base_sha}"):
            return {"tree": {"sha": base_tree_sha}}
        if path.endswith(f"/git/trees/{base_tree_sha}"):
            return {"truncated": False, "tree": []}
        if path.endswith("/pulls") and method == "GET":
            return []
        if path.endswith("/git/blobs"):
            return {"sha": blob_sha}
        if path.endswith("/git/trees") and method == "POST":
            return {"sha": generated_tree_sha}
        if path.endswith("/git/commits") and method == "POST":
            return {"sha": commit_sha}
        if path.endswith("/git/refs") and method == "POST":
            return {}
        if path.endswith("/pulls") and method == "POST":
            return {
                "number": 7,
                "title": "Add hosting configuration",
                "state": "open",
                "head": {"ref": "developers-hub/config-0123456789abcdef", "sha": commit_sha},
                "html_url": "https://github.com/acme/api/pull/7",
                "created_at": "2026-01-01T00:00:00Z",
                "updated_at": "2026-01-01T00:00:00Z",
            }
        if path.endswith("/git/ref/heads/developers-hub/config-0123456789abcdef"):
            raise HubApplicationError(
                "provider_resource_not_found", "GitHub resource was not found", kind="not_found"
            )
        raise AssertionError((method, path, params, json))

    monkeypatch.setattr(adapter.client, "request", request)
    pull_request = asyncio.run(
        adapter.create_configuration_pull_request(
            GitHubInstallation(installation_id=456),
            repository="acme/api",
            default_branch="main",
            branch="developers-hub/config-0123456789abcdef",
            title="Add hosting configuration",
            body="Review generated hosting configuration.",
            files=(SourceArchiveContent("hub.yaml", b"format_version: 1\n"),),
        )
    )

    assert pull_request.number == 7
    created_tree = next(request[3] for request in requests if request[1].endswith("/git/trees"))
    assert created_tree == {
        "base_tree": base_tree_sha,
        "tree": [{"path": "hub.yaml", "mode": "100644", "type": "blob", "sha": blob_sha}],
    }
    assert any(request[1].endswith("/git/refs") and request[0] == "POST" for request in requests)


def test_github_configuration_pull_request_preserves_conflicting_customer_files(monkeypatch):
    client = GitHubClient()
    adapter = GitHubConfiguration(client)
    base_sha, base_tree_sha = "a" * 40, "b" * 40
    commit_sha, generated_tree_sha, blob_sha = "c" * 40, "d" * 40, "e" * 40
    requests = []

    async def request(credential, method, path, *, params=None, json=None, expected=None):
        requests.append((method, path, params, json))
        if path.endswith("/git/ref/heads/main"):
            return {"object": {"sha": base_sha}}
        if path.endswith(f"/git/commits/{base_sha}"):
            return {"tree": {"sha": base_tree_sha}}
        if path.endswith(f"/git/trees/{base_tree_sha}"):
            return {
                "truncated": False,
                "tree": [{"path": "hub.yaml", "type": "blob", "sha": "f" * 40}],
            }
        if path.endswith(f"/git/blobs/{'f' * 40}"):
            existing_content = b"customer's existing configuration"
            content = base64.b64encode(existing_content).decode("ascii")
            return {"content": content, "encoding": "base64", "size": len(existing_content)}
        if path.endswith("/pulls") and method == "GET":
            return []
        if path.endswith("/git/ref/heads/developers-hub/config-0123456789abcdef"):
            raise HubApplicationError(
                "provider_resource_not_found", "GitHub resource was not found", kind="not_found"
            )
        if path.endswith("/git/blobs"):
            return {"sha": blob_sha}
        if path.endswith("/git/trees") and method == "POST":
            return {"sha": generated_tree_sha}
        if path.endswith("/git/commits") and method == "POST":
            return {"sha": commit_sha}
        if path.endswith("/git/refs") and method == "POST":
            return {}
        if path.endswith("/pulls") and method == "POST":
            return {
                "number": 8,
                "title": "Update hosting configuration",
                "state": "open",
                "head": {"ref": "developers-hub/config-0123456789abcdef", "sha": commit_sha},
                "html_url": "https://github.com/acme/api/pull/8",
                "created_at": "2026-01-01T00:00:00Z",
                "updated_at": "2026-01-01T00:00:00Z",
            }
        raise AssertionError((method, path, params, json))

    monkeypatch.setattr(adapter.client, "request", request)
    with pytest.raises(HubApplicationError, match="conflicts with an existing customer file"):
        asyncio.run(
            adapter.create_configuration_pull_request(
                GitHubInstallation(installation_id=456),
                repository="acme/api",
                default_branch="main",
                branch="developers-hub/config-0123456789abcdef",
                title="Update hosting configuration",
                body="Review generated hosting configuration.",
                files=(SourceArchiveContent("hub.yaml", b"proposed value"),),
            )
        )

    assert not any(method == "POST" for method, *_ in requests)


def test_github_configuration_pull_request_retry_verifies_existing_branch_contents(monkeypatch):
    client = GitHubClient()
    adapter = GitHubConfiguration(client)
    base_sha, base_tree_sha = "a" * 40, "b" * 40
    branch_sha, branch_tree_sha, blob_sha = "c" * 40, "d" * 40, "e" * 40
    content = b"format_version: 1\n"
    encoded = base64.b64encode(content).decode("ascii")
    writes = []

    async def request(credential, method, path, *, params=None, json=None, expected=None):
        if path.endswith("/git/ref/heads/main"):
            return {"object": {"sha": base_sha}}
        if path.endswith(f"/git/commits/{base_sha}"):
            return {"tree": {"sha": base_tree_sha}}
        if path.endswith(f"/git/trees/{base_tree_sha}"):
            return {
                "truncated": False,
                "tree": [],
            }
        if path.endswith("/pulls") and method == "GET":
            return [
                {
                    "number": 7,
                    "title": "Add hosting configuration",
                    "state": "open",
                    "head": {
                        "ref": "developers-hub/config-0123456789abcdef",
                        "sha": branch_sha,
                    },
                    "html_url": "https://github.com/acme/api/pull/7",
                    "created_at": "2026-01-01T00:00:00Z",
                    "updated_at": "2026-01-01T00:00:00Z",
                }
            ]
        if path.endswith("/git/ref/heads/developers-hub/config-0123456789abcdef"):
            return {"object": {"sha": branch_sha}}
        if path.endswith(f"/git/commits/{branch_sha}"):
            return {"tree": {"sha": branch_tree_sha}, "parents": [{"sha": base_sha}]}
        if path.endswith(f"/git/trees/{branch_tree_sha}"):
            return {
                "truncated": False,
                "tree": [{"path": "hub.yaml", "type": "blob", "sha": blob_sha}],
            }
        if path.endswith(f"/compare/{base_sha}...{branch_sha}"):
            return {
                "total_commits": 1,
                "files": [{"filename": "hub.yaml", "status": "added"}],
            }
        if path.endswith(f"/git/blobs/{blob_sha}"):
            return {"content": encoded, "encoding": "base64", "size": len(content)}
        if method != "GET":
            writes.append((method, path))
        raise AssertionError((method, path, params, json))

    monkeypatch.setattr(adapter.client, "request", request)
    pull_request = asyncio.run(
        adapter.create_configuration_pull_request(
            GitHubInstallation(installation_id=456),
            repository="acme/api",
            default_branch="main",
            branch="developers-hub/config-0123456789abcdef",
            title="Add hosting configuration",
            body="Review generated hosting configuration.",
            files=(SourceArchiveContent("hub.yaml", content),),
        )
    )

    assert pull_request.number == 7
    assert writes == []


def test_github_pull_request_status_counts_only_latest_approvals_for_current_head(monkeypatch):
    client = GitHubClient()
    adapter = GitHubDelivery(client)
    head_sha = "a" * 40
    requests = []

    def review(login, state, commit_id, submitted_at="2026-01-01T00:00:00Z"):
        return {
            "user": {"login": login},
            "state": state,
            "commit_id": commit_id,
            "submitted_at": submitted_at,
        }

    first_page = [review(f"reviewer-{index}", "COMMENTED", head_sha) for index in range(100)]
    second_page = [
        review("alice", "APPROVED", head_sha),
        review("bob", "APPROVED", "b" * 40),
        review("alice", "CHANGES_REQUESTED", head_sha),
        review("carol", "APPROVED", head_sha),
    ]

    async def request(credential, method, path, *, params=None, json=None, expected=None):
        requests.append((path, params))
        if path.endswith("/pulls/7"):
            return {
                "number": 7,
                "title": "Add hosting configuration",
                "state": "open",
                "head": {"ref": "developers-hub/config-0123456789abcdef", "sha": head_sha},
                "base": {"ref": "main"},
                "merged": False,
                "html_url": "https://github.com/acme/api/pull/7",
                "created_at": "2026-01-01T00:00:00Z",
                "updated_at": "2026-01-01T00:00:00Z",
            }
        if path.endswith("/pulls/7/reviews"):
            return first_page if params["page"] == 1 else second_page
        raise AssertionError((method, path, params, json))

    monkeypatch.setattr(adapter.client, "request", request)
    status = asyncio.run(
        adapter.get_pull_request_review_status(
            GitHubInstallation(installation_id=456), "acme/api", 7
        )
    )

    assert status.number == 7
    assert status.merged is False
    assert status.base_branch == "main"
    assert status.head_commit_sha == head_sha
    assert status.approved_review_count == 1
    assert requests[-1][1] == {"per_page": 100, "page": 2}


def test_github_branch_listing_parses_only_valid_immutable_heads(monkeypatch):
    client = GitHubClient()
    adapter = GitHubDelivery(client)
    requested = {}

    async def request(access_token, method, path, *, params=None, **kwargs):
        requested.update(token=access_token, method=method, path=path, params=params)
        return [{"name": "main", "commit": {"sha": "f" * 40}}]

    monkeypatch.setattr(adapter.client, "request", request)
    credential = GitHubInstallation(installation_id=456)
    branches = asyncio.run(adapter.list_branches(credential, "owner/repository"))

    assert requested == {
        "token": credential,
        "method": "GET",
        "path": "/repos/owner/repository/branches",
        "params": {"per_page": 100, "page": 1},
    }
    assert branches[0].name == "main"
    assert branches[0].commit_sha == "f" * 40


def test_github_workflow_dispatch_returns_run_id_from_create_event(monkeypatch):
    client = GitHubClient()
    adapter = GitHubDelivery(client)
    calls = []

    async def request(credential, method, path, *, params=None, json=None, expected=None):
        calls.append((credential, method, path, params, json, expected))
        return {"workflow_run_id": 987654}

    monkeypatch.setattr(adapter.client, "request", request)
    credential = GitHubInstallation(installation_id=456)
    run_id = asyncio.run(
        adapter.trigger_workflow(
            credential,
            "owner/repository",
            "123",
            "main",
            {"region": "eu-central-1"},
        )
    )

    assert run_id == "987654"
    assert calls == [
        (
            credential,
            "POST",
            "/repos/owner/repository/actions/workflows/123/dispatches",
            None,
            {
                "ref": "main",
                "inputs": {"region": "eu-central-1"},
                "return_run_details": True,
            },
            {200, 204},
        )
    ]


def test_trigger_workflow_handler_preserves_provider_run_identity(monkeypatch):
    adapter = GitHubDelivery(GitHubClient())
    repository_id = uuid4()
    project_id = uuid4()

    class Queries:
        async def get_repository_provider_context(self, *, project_id, repository_id):
            return RepositoryProviderContext(
                repository_slug="owner/repository",
                repository_connected=True,
                connector_connected=True,
                installation_id=456,
            )

    async def request(_credential, _method, _path, **_kwargs):
        return {"workflow_run_id": 987654}

    monkeypatch.setattr(adapter.client, "request", request)

    class RequestRepository:
        async def reserve_workflow_action(self, **kwargs):
            return WorkflowActionRequestAttempt(
                id=uuid4(),
                fingerprint=kwargs["fingerprint"],
                state="pending",
                run_id=None,
                created=True,
            )

        async def complete_workflow_action(self, **_kwargs):
            return True

    handler = TriggerWorkflowHandler(
        Queries(), RequestRepository(), adapter, AuthenticatedPrincipal(uuid4(), uuid4())
    )
    command = TriggerWorkflowCommand(
        project_id=project_id,
        repository_id=repository_id,
        workflow_id="123",
        branch="main",
        idempotency_key="dispatch-1",
    )
    external_call = asyncio.run(handler.prepare_external(command))
    result = asyncio.run(external_call.execute())

    assert result.repository_id == repository_id
    assert result.run_id == "987654"


def test_trigger_workflow_handler_replays_completed_request_without_provider_call():
    repository_id = uuid4()
    principal = AuthenticatedPrincipal(uuid4(), uuid4())
    command = TriggerWorkflowCommand(
        project_id=uuid4(),
        repository_id=repository_id,
        workflow_id="123",
        branch="main",
        idempotency_key="dispatch-replay",
    )

    class Queries:
        async def get_repository_provider_context(self, *, project_id, repository_id):
            return RepositoryProviderContext("owner/repository", True, True, 456)

    class Requests:
        async def reserve_workflow_action(self, **kwargs):
            return WorkflowActionRequestAttempt(
                id=uuid4(),
                fingerprint=kwargs["fingerprint"],
                state="completed",
                run_id="987654",
                created=False,
            )

        async def complete_workflow_action(self, **_kwargs):
            raise AssertionError("a replay does not persist provider work")

    class Provider:
        async def trigger_workflow(self, *_args):
            raise AssertionError("a replay must not call the provider")

    handler = TriggerWorkflowHandler(Queries(), Requests(), Provider(), principal)
    call = asyncio.run(handler.prepare_external(command))
    result = asyncio.run(call.execute())
    assert result.run_id == "987654"
    assert result.replayed is True


def test_trigger_workflow_handler_rejects_reuse_with_different_payload():
    command = TriggerWorkflowCommand(
        project_id=uuid4(),
        repository_id=uuid4(),
        workflow_id="123",
        branch="main",
        idempotency_key="dispatch-conflict",
    )

    class Queries:
        async def get_repository_provider_context(self, *, project_id, repository_id):
            return RepositoryProviderContext("owner/repository", True, True, 456)

    class Requests:
        async def reserve_workflow_action(self, **kwargs):
            return WorkflowActionRequestAttempt(
                id=uuid4(), fingerprint="0" * 64, state="completed", run_id="987654", created=False
            )

    handler = TriggerWorkflowHandler(
        Queries(), Requests(), object(), AuthenticatedPrincipal(uuid4(), uuid4())
    )
    with pytest.raises(HubApplicationError) as error:
        asyncio.run(handler.prepare_external(command))
    assert error.value.code == "idempotency_conflict"


def test_trigger_workflow_handler_rejects_in_progress_duplicate_without_provider_call():
    command = TriggerWorkflowCommand(
        project_id=uuid4(),
        repository_id=uuid4(),
        workflow_id="123",
        branch="main",
        idempotency_key="dispatch-pending",
    )

    class Queries:
        async def get_repository_provider_context(self, *, project_id, repository_id):
            return RepositoryProviderContext("owner/repository", True, True, 456)

    class Requests:
        async def reserve_workflow_action(self, **kwargs):
            return WorkflowActionRequestAttempt(
                id=uuid4(),
                fingerprint=kwargs["fingerprint"],
                state="pending",
                run_id=None,
                created=False,
            )

    handler = TriggerWorkflowHandler(
        Queries(), Requests(), object(), AuthenticatedPrincipal(uuid4(), uuid4())
    )
    with pytest.raises(HubApplicationError) as error:
        asyncio.run(handler.prepare_external(command))
    assert error.value.code == "workflow_action_in_progress"


def test_trigger_workflow_handler_reports_uncertain_outcome_without_retrying():
    command = TriggerWorkflowCommand(
        project_id=uuid4(),
        repository_id=uuid4(),
        workflow_id="123",
        branch="main",
        idempotency_key="dispatch-uncertain",
    )

    class Queries:
        async def get_repository_provider_context(self, *, project_id, repository_id):
            return RepositoryProviderContext("owner/repository", True, True, 456)

    class Requests:
        async def reserve_workflow_action(self, **kwargs):
            return WorkflowActionRequestAttempt(
                id=uuid4(),
                fingerprint=kwargs["fingerprint"],
                state="uncertain",
                run_id=None,
                created=False,
            )

    handler = TriggerWorkflowHandler(
        Queries(), Requests(), object(), AuthenticatedPrincipal(uuid4(), uuid4())
    )
    with pytest.raises(HubApplicationError) as error:
        asyncio.run(handler.prepare_external(command))
    assert error.value.code == "workflow_action_outcome_unknown"


def test_workflow_action_replays_a_persisted_provider_rejection():
    command = TriggerWorkflowCommand(
        project_id=uuid4(),
        repository_id=uuid4(),
        workflow_id="123",
        branch="main",
        idempotency_key="dispatch-rejected",
    )

    class Queries:
        async def get_repository_provider_context(self, *, project_id, repository_id):
            return RepositoryProviderContext("owner/repository", True, True, 456)

    class Requests:
        async def reserve_workflow_action(self, **kwargs):
            return WorkflowActionRequestAttempt(
                id=uuid4(),
                fingerprint=kwargs["fingerprint"],
                state="rejected",
                run_id=None,
                created=False,
                failure_code="providerrequest_invalid",
                failure_kind="invalid",
            )

    handler = TriggerWorkflowHandler(
        Queries(), Requests(), object(), AuthenticatedPrincipal(uuid4(), uuid4())
    )
    with pytest.raises(HubApplicationError) as error:
        asyncio.run(handler.prepare_external(command))
    assert error.value.code == "providerrequest_invalid"
    assert error.value.kind == "invalid"


def test_workflow_action_records_uncertain_provider_outcomes_without_retrying():
    request_id = uuid4()
    rejected = []
    uncertain = []

    class Requests:
        async def reserve_workflow_action(self, **kwargs):
            return WorkflowActionRequestAttempt(
                id=request_id,
                fingerprint=kwargs["fingerprint"],
                state="pending",
                run_id=None,
                created=False,
            )

        async def reject_workflow_action(self, **kwargs):
            rejected.append(kwargs)
            return True

        async def mark_workflow_action_uncertain(self, **kwargs):
            uncertain.append(kwargs)
            return True

    handler = TriggerWorkflowHandler(
        object(), Requests(), object(), AuthenticatedPrincipal(uuid4(), uuid4())
    )
    command = TriggerWorkflowCommand(
        project_id=uuid4(),
        repository_id=uuid4(),
        workflow_id="123",
        branch="main",
        idempotency_key="dispatch-known-rejection",
    )
    asyncio.run(
        handler.fail_external(
            command,
            HubApplicationError("providerrequest_invalid", "Rejected", kind="invalid"),
        )
    )
    assert rejected == [
        {
            "request_id": request_id,
            "failure_code": "providerrequest_invalid",
            "failure_kind": "invalid",
        }
    ]
    asyncio.run(
        handler.fail_external(
            command,
            HubApplicationError("provider_unavailable", "Uncertain", kind="upstream_failure"),
        )
    )
    assert len(rejected) == 1
    assert uncertain == [{"request_id": request_id}]


def test_definite_workflow_rejection_resolves_an_uncertain_request():
    request_id = uuid4()
    rejected = []

    class Requests:
        async def reserve_workflow_action(self, **kwargs):
            return WorkflowActionRequestAttempt(
                id=request_id,
                fingerprint=kwargs["fingerprint"],
                state="uncertain",
                run_id=None,
                created=False,
            )

        async def reject_workflow_action(self, **kwargs):
            rejected.append(kwargs)
            return True

        async def mark_workflow_action_uncertain(self, **_kwargs):
            raise AssertionError("A definite provider rejection must not remain uncertain")

    handler = TriggerWorkflowHandler(
        object(), Requests(), object(), AuthenticatedPrincipal(uuid4(), uuid4())
    )
    command = TriggerWorkflowCommand(
        project_id=uuid4(),
        repository_id=uuid4(),
        workflow_id="123",
        branch="main",
        idempotency_key="dispatch-late-rejection",
    )
    asyncio.run(
        handler.fail_external(
            command,
            HubApplicationError("workflow_not_found", "Not found", kind="not_found"),
        )
    )
    assert rejected == [
        {
            "request_id": request_id,
            "failure_code": "workflow_not_found",
            "failure_kind": "not_found",
        }
    ]


def test_github_workflow_dispatch_supports_providers_without_run_details(monkeypatch):
    adapter = GitHubDelivery(GitHubClient())
    calls = []

    async def request(_credential, method, path, *, expected=None, **_kwargs):
        calls.append((method, path, expected))
        return {}

    monkeypatch.setattr(adapter.client, "request", request)
    run_id = asyncio.run(
        adapter.trigger_workflow(
            GitHubInstallation(installation_id=456),
            "owner/repository",
            "123",
            "main",
            {},
        )
    )

    assert run_id is None
    assert calls == [
        (
            "POST",
            "/repos/owner/repository/actions/workflows/123/dispatches",
            {200, 204},
        )
    ]


def test_github_branch_listing_fails_instead_of_silently_truncating(monkeypatch):
    client = GitHubClient()
    adapter = GitHubDelivery(client)
    monkeypatch.setattr("hub.infra.source_control.github.delivery._MAX_GITHUB_LIST_PAGES", 2)
    requested_pages = []

    async def request(_credential, _method, _path, *, params=None, **_kwargs):
        requested_pages.append(params["page"])
        return [{"name": f"branch-{index}", "commit": {"sha": "f" * 40}} for index in range(100)]

    monkeypatch.setattr(adapter.client, "request", request)

    with pytest.raises(HubApplicationError) as error:
        asyncio.run(adapter.list_branches(GitHubInstallation(installation_id=456), "o/r"))

    assert error.value.code == "provider_list_too_large"
    assert requested_pages == [1, 2]


@pytest.mark.parametrize(
    "list_method, response_key",
    [("list_workflows", "workflows"), ("list_workflow_runs", "workflow_runs")],
)
def test_github_delivery_listings_read_all_pages(monkeypatch, list_method, response_key):
    client = GitHubClient()
    adapter = GitHubDelivery(client)
    monkeypatch.setattr("hub.infra.source_control.github.delivery._MAX_GITHUB_LIST_PAGES", 2)
    requested_pages = []

    async def request(_credential, _method, _path, *, params=None, **_kwargs):
        page = params["page"]
        requested_pages.append(page)
        count = 100 if page == 1 else 1
        if response_key == "workflows":
            items = [
                {
                    "id": index + 1,
                    "name": "CI",
                    "path": ".github/workflows/ci.yml",
                    "state": "active",
                    "html_url": "https://github.com/o/r/actions/workflows/1",
                }
                for index in range(count)
            ]
        else:
            items = [
                {
                    "id": index + 1,
                    "workflow_id": 9,
                    "name": "CI",
                    "status": "completed",
                    "conclusion": "success",
                    "event": "push",
                    "head_branch": "main",
                    "head_sha": "f" * 40,
                    "html_url": "https://github.com/o/r/actions/runs/1",
                    "created_at": "2025-01-01T00:00:00Z",
                    "updated_at": "2025-01-01T00:01:00Z",
                }
                for index in range(count)
            ]
        return {response_key: items}

    monkeypatch.setattr(adapter.client, "request", request)
    if list_method == "list_workflows":
        results = asyncio.run(
            adapter.list_workflows(GitHubInstallation(installation_id=456), "o/r")
        )
    else:
        results = asyncio.run(
            adapter.list_workflow_runs(GitHubInstallation(installation_id=456), "o/r", None)
        )

    assert len(results) == 101
    assert requested_pages == [1, 2]


def test_github_delivery_listing_fetches_only_pages_needed_for_cursor(monkeypatch):
    adapter = GitHubDelivery(GitHubClient())
    requested_pages = []

    async def request(_credential, _method, _path, *, params=None, **_kwargs):
        page = params["page"]
        requested_pages.append(page)
        return {
            "workflows": [
                {
                    "id": (page - 1) * 100 + index + 1,
                    "name": f"CI {index}",
                    "path": ".github/workflows/ci.yml",
                    "state": "active",
                    "html_url": "https://github.com/o/r/actions/workflows/1",
                }
                for index in range(100)
            ]
        }

    monkeypatch.setattr(adapter.client, "request", request)
    results = asyncio.run(
        adapter.list_workflows(GitHubInstallation(installation_id=456), "o/r", offset=99, limit=3)
    )

    assert [workflow.id for workflow in results] == ["100", "101", "102"]
    assert requested_pages == [1, 2]


def test_github_pull_request_listing_reads_all_pages(monkeypatch):
    client = GitHubClient()
    adapter = GitHubDelivery(client)
    requested_pages = []

    async def request(_credential, _method, _path, *, params=None, **_kwargs):
        page = params["page"]
        requested_pages.append(page)
        count = 100 if page == 1 else 1
        return [
            {
                "number": index + 1,
                "title": "Pull request",
                "state": "open",
                "head": {"ref": "main", "sha": "f" * 40},
                "html_url": "https://github.com/o/r/pull/1",
                "created_at": "2025-01-01T00:00:00Z",
                "updated_at": "2025-01-01T00:01:00Z",
            }
            for index in range(count)
        ]

    monkeypatch.setattr("hub.infra.source_control.github.delivery._MAX_GITHUB_LIST_PAGES", 2)
    monkeypatch.setattr(adapter.client, "request", request)

    pull_requests = asyncio.run(
        adapter.list_pull_requests(GitHubInstallation(installation_id=456), "o/r")
    )

    assert len(pull_requests) == 101
    assert requested_pages == [1, 2]


def test_github_deployment_listing_reads_all_pages(monkeypatch):
    client = GitHubClient()
    adapter = GitHubDelivery(client)
    requested_pages = []

    async def request(_credential, _method, path, *, params=None, **_kwargs):
        if path.endswith("/statuses"):
            return []
        page = params["page"]
        requested_pages.append(page)
        count = 100 if page == 1 else 1
        return [
            {
                "id": index + 1,
                "environment": "preview",
                "created_at": "2025-01-01T00:00:00Z",
            }
            for index in range(count)
        ]

    monkeypatch.setattr("hub.infra.source_control.github.delivery._MAX_GITHUB_LIST_PAGES", 2)
    monkeypatch.setattr(adapter.client, "request", request)

    deployments = asyncio.run(
        adapter.list_deployments(GitHubInstallation(installation_id=456), "o/r")
    )

    assert len(deployments) == 101
    assert requested_pages == [1, 2]


def test_github_source_resolution_encodes_ref_and_rejects_untrusted_sha(monkeypatch):
    client = GitHubClient()
    adapter = GitHubSource(client)
    requested = {}

    async def request(access_token, method, path, **kwargs):
        requested.update(token=access_token, method=method, path=path)
        return {"sha": "a" * 40}

    monkeypatch.setattr(adapter.client, "request", request)
    commit = asyncio.run(
        adapter.resolve_commit(
            GitHubInstallation(installation_id=456),
            "owner/repository",
            "feature/x",
        )
    )

    assert requested["path"] == "/repos/owner/repository/commits/feature%2Fx"
    assert commit.sha == "a" * 40

    async def invalid_request(*args, **kwargs):
        return {"sha": "branch-name"}

    monkeypatch.setattr(adapter.client, "request", invalid_request)
    with pytest.raises(HubApplicationError):
        asyncio.run(
            adapter.resolve_commit(
                GitHubInstallation(installation_id=456), "owner/repository", "main"
            )
        )


def _zip_archive(entries):
    output = BytesIO()
    with ZipFile(output, "w", ZIP_DEFLATED) as archive:
        for name, content, mode in entries:
            info = ZipInfo(name)
            if mode is not None:
                info.create_system = 3
                info.external_attr = mode << 16
            archive.writestr(info, content)
    return output.getvalue()


def test_github_source_archive_is_pinned_to_sha_and_validates_zip_contents(monkeypatch):
    payload = _zip_archive(
        [("owner-repository-commit/service/Dockerfile", b"FROM scratch\n", None)]
    )
    requests = []

    def handle(request):
        requests.append(request)
        return httpx.Response(200, content=payload, request=request)

    http_client = httpx.AsyncClient(
        base_url="https://api.github.com", transport=httpx.MockTransport(handle)
    )
    client = GitHubClient()
    adapter = GitHubSource(client)

    async def client_for(credential, **kwargs):
        return (
            http_client,
            {
                "Authorization": "Bearer installation-token",
                "Accept": "application/zip",
            },
        )

    monkeypatch.setattr(adapter.client, "authenticated_client", client_for)
    revision = SourceRevision("a" * 40)
    result = asyncio.run(
        adapter.get_source_archive(
            GitHubInstallation(installation_id=456), "owner/repository", revision
        )
    )

    assert result.source_revision == revision
    assert result.content == payload
    assert "secret-token" not in repr(result)
    assert len(requests) == 1
    assert requests[0].url.path == f"/repos/owner/repository/zipball/{revision.commit_sha}"
    assert requests[0].headers["Authorization"] == "Bearer installation-token"


@pytest.mark.parametrize(
    "entry",
    [
        ("root/../escape", b"bad", None),
        ("root/link", b"target", S_IFLNK | 0o777),
        ("/root/absolute", b"bad", None),
    ],
)
def test_github_source_archive_rejects_traversal_and_symlinks(entry):
    archive = _zip_archive([entry])
    with pytest.raises(HubApplicationError) as error:
        GitHubSource._validate_source_archive(archive)
    assert error.value.code == "provider_response_invalid"


@pytest.mark.parametrize(
    "entries",
    [
        [
            ("root/app", b"file", None),
            ("root/app/Dockerfile", b"FROM scratch", None),
        ],
        [
            ("root/app/Dockerfile", b"FROM scratch", None),
            ("root/app", b"file", None),
        ],
        [
            ("root/app/", b"", None),
            ("root/app", b"file", None),
        ],
    ],
)
def test_github_source_archive_rejects_file_directory_collisions(entries):
    archive = _zip_archive(entries)

    with pytest.raises(HubApplicationError) as error:
        GitHubSource._validate_source_archive(archive)

    assert error.value.code == "provider_response_invalid"


def test_github_source_archive_enforces_per_file_and_expanded_size_limits(monkeypatch):
    archive = _zip_archive(
        [
            ("root/one.txt", b"ab", None),
            ("root/two.txt", b"cd", None),
        ]
    )
    monkeypatch.setattr("hub.infra.source_control.github.source._MAX_ARCHIVE_FILE_BYTES", 1)
    with pytest.raises(HubApplicationError) as per_file:
        GitHubSource._validate_source_archive(archive)
    assert per_file.value.code == "source_archive_too_large"

    monkeypatch.setattr("hub.infra.source_control.github.source._MAX_ARCHIVE_FILE_BYTES", 3)
    monkeypatch.setattr("hub.infra.source_control.github.source._MAX_ARCHIVE_EXPANDED_BYTES", 3)
    with pytest.raises(HubApplicationError) as total:
        GitHubSource._validate_source_archive(archive)
    assert total.value.code == "source_archive_too_large"


def test_github_source_archive_rejects_non_sha_and_cross_host_redirect(monkeypatch):
    client = GitHubClient()
    adapter = GitHubSource(client)
    with pytest.raises(HubApplicationError) as invalid_revision:
        asyncio.run(
            adapter.get_source_archive(
                GitHubInstallation(installation_id=456), "owner/repository", "main"
            )
        )
    assert invalid_revision.value.code == "source_revision_invalid"

    untrusted_authorization = []

    def redirect_to_untrusted_host(request):
        if request.url.host == "api.github.com":
            return httpx.Response(
                302, headers={"Location": "https://evil.test/archive.zip"}, request=request
            )
        untrusted_authorization.append(request.headers.get("Authorization"))
        return httpx.Response(200, content=b"not a zip", request=request)

    client = httpx.AsyncClient(
        base_url="https://api.github.com",
        follow_redirects=True,
        transport=httpx.MockTransport(redirect_to_untrusted_host),
    )

    async def client_for(*_args, **_kwargs):
        return client, {"Authorization": "Bearer token"}

    monkeypatch.setattr(adapter.client, "authenticated_client", client_for)
    with pytest.raises(HubApplicationError):
        asyncio.run(
            adapter.get_source_archive(
                GitHubInstallation(installation_id=456),
                "owner/repository",
                SourceRevision("b" * 40),
            )
        )
    assert untrusted_authorization == []


def test_github_source_archive_follows_only_allowed_https_redirect_without_token(monkeypatch):
    payload = _zip_archive([("repo-commit/Dockerfile", b"FROM scratch\n", None)])
    requests = []

    def redirect_to_codeload(request):
        requests.append(request)
        if request.url.host == "api.github.com":
            return httpx.Response(
                302,
                headers={"Location": "https://codeload.github.com/owner/repository/archive.zip"},
                request=request,
            )
        return httpx.Response(200, content=payload, request=request)

    http_client = httpx.AsyncClient(
        base_url="https://api.github.com", transport=httpx.MockTransport(redirect_to_codeload)
    )
    client = GitHubClient()
    adapter = GitHubSource(client)

    async def client_for(*_args, **_kwargs):
        return http_client, {"Authorization": "Bearer token"}

    monkeypatch.setattr(adapter.client, "authenticated_client", client_for)

    result = asyncio.run(
        adapter.get_source_archive(
            GitHubInstallation(installation_id=456),
            "owner/repository",
            SourceRevision("c" * 40),
        )
    )

    assert result.content == payload
    assert [request.url.host for request in requests] == [
        "api.github.com",
        "codeload.github.com",
    ]
    assert requests[0].headers["Authorization"] == "Bearer token"
    assert "Authorization" not in requests[1].headers


def test_list_pull_requests_returns_provider_head_sha_from_authorized_repository():
    class GitHub:
        async def list_pull_requests(
            self, access_token, repository, state, *, offset=0, limit=None
        ):
            assert access_token == GitHubInstallation(installation_id=456)
            assert repository == "owner/repository"
            assert state == "all"
            rows = (
                GitHubPullRequest(
                    number=3,
                    title="Preview",
                    state="open",
                    head_branch="feature/preview",
                    head_commit_sha="b" * 40,
                    web_url="https://github.com/owner/repository/pull/3",
                    created_at=datetime.fromisoformat("2026-01-02T03:04:00+00:00"),
                    updated_at=datetime.fromisoformat("2026-01-02T03:04:00+00:00"),
                ),
                GitHubPullRequest(
                    number=2,
                    title="Previous change",
                    state="closed",
                    head_branch="feature/previous",
                    head_commit_sha="c" * 40,
                    web_url="https://github.com/owner/repository/pull/2",
                    created_at=datetime.fromisoformat("2026-01-01T03:04:00+00:00"),
                    updated_at=datetime.fromisoformat("2026-01-02T03:04:00+00:00"),
                ),
            )
            return rows[offset : None if limit is None else offset + limit]

    project_id, repository_id = uuid4(), uuid4()
    integrations = IntegrationStoreFake()
    handler = ListPullRequestsHandler(integrations, GitHub())
    call = asyncio.run(
        handler.prepare_external(
            ListPullRequestsQuery(project_id=project_id, repository_id=repository_id, state="all")
        )
    )
    result = asyncio.run(call.execute())

    assert integrations.scope == (project_id, repository_id)
    assert result.items[0].head_commit_sha == "b" * 40
    assert result.items[1].state == "closed"


def test_get_pull_request_returns_immutable_revision_from_scoped_provider():
    class GitHub:
        async def get_pull_request(self, access_token, repository, number):
            assert (access_token, repository, number) == (
                GitHubInstallation(installation_id=456),
                "owner/repository",
                17,
            )
            return GitHubPullRequest(
                number=17,
                title="Closed PR",
                state="closed",
                head_branch="feature/one",
                head_commit_sha="c" * 40,
                web_url="https://github.com/owner/repository/pull/17",
                created_at=datetime.fromisoformat("2026-01-02T03:04:00+00:00"),
                updated_at=datetime.fromisoformat("2026-01-02T03:04:00+00:00"),
            )

    project_id, repository_id = uuid4(), uuid4()
    integrations = IntegrationStoreFake()
    handler = GetPullRequestHandler(integrations, GitHub())
    query = GetPullRequestQuery(
        project_id=project_id,
        repository_id=repository_id,
        pull_request_number=17,
    )
    call = asyncio.run(handler.prepare_external(query))
    result = asyncio.run(call.execute())

    assert integrations.scope == (project_id, repository_id)
    assert result.state == "closed"
    assert result.head_commit_sha == "c" * 40


def test_repository_provider_access_keeps_slug_and_secret_in_one_scoped_contract():
    access = RepositoryProviderAccess("octo/repo", GitHubInstallation(installation_id=456))
    assert access.slug == "octo/repo"
    assert access.installation == GitHubInstallation(installation_id=456)
    assert "token" not in repr(access)


def test_resolve_source_revision_returns_domain_validated_commit_from_scoped_repository():
    class GitHub:
        async def resolve_commit(self, access_token, repository, ref):
            assert (access_token, repository, ref) == (
                GitHubInstallation(installation_id=456),
                "owner/repository",
                "feature/work",
            )
            return GitHubCommit(sha="d" * 40)

    project_id, repository_id = uuid4(), uuid4()
    integrations = IntegrationStoreFake()
    handler = ResolveSourceRevisionHandler(integrations, GitHub())
    query = ResolveSourceRevisionQuery(
        project_id=project_id, repository_id=repository_id, ref="feature/work"
    )
    call = asyncio.run(handler.prepare_external(query))
    result = asyncio.run(call.execute())

    assert integrations.scope == (project_id, repository_id)
    assert result.requested_ref == "feature/work"
    assert result.commit_sha == "d" * 40


def test_list_branches_returns_exact_commit_heads_from_authorized_repository():
    class GitHub:
        async def list_branches(self, access_token, repository, *, offset=0, limit=None):
            assert (access_token, repository) == (
                GitHubInstallation(installation_id=456),
                "owner/repository",
            )
            rows = (
                GitHubBranch(name="main", commit_sha="e" * 40),
                GitHubBranch(name="release", commit_sha="f" * 40),
            )
            return rows[offset : None if limit is None else offset + limit]

    project_id, repository_id = uuid4(), uuid4()
    integrations = IntegrationStoreFake()
    handler = ListBranchesHandler(integrations, GitHub())
    query = ListBranchesQuery(project_id=project_id, repository_id=repository_id, offset=1, limit=1)
    call = asyncio.run(handler.prepare_external(query))
    result = asyncio.run(call.execute())

    assert integrations.scope == (project_id, repository_id)
    assert [item.name for item in result.items] == ["release"]
    assert result.items[0].commit_sha == "f" * 40
    assert result.has_more is False


@pytest.mark.parametrize(
    "ref",
    [
        "../admin",
        "main..evil",
        "/main",
        "main/",
        "feature/.hidden",
        "bad ref",
        "feature/[unsafe]",
        "@",
    ],
)
def test_resolve_source_revision_rejects_malformed_git_ref_before_provider_call(ref: str):
    class GitHub:
        async def resolve_commit(self, *args):
            raise AssertionError("invalid refs must never reach GitHub")

    handler = ResolveSourceRevisionHandler(IntegrationStoreFake(), GitHub())
    query = ResolveSourceRevisionQuery(project_id=uuid4(), repository_id=uuid4(), ref=ref)
    with pytest.raises(HubApplicationError, match="Source reference is invalid"):
        asyncio.run(handler.prepare_external(query))


def test_github_deployment_environment_secret_uses_libsodium_sealed_box(monkeypatch):
    client = GitHubClient()
    adapter = GitHubDelivery(client)
    secret_key = PrivateKey.generate()
    public_key = base64.b64encode(bytes(secret_key.public_key)).decode("ascii")
    requests = []
    configured = None

    async def request(credential, method, path, *, params=None, json=None, expected=None):
        nonlocal configured
        requests.append((method, path, json))
        if method == "GET" and path.endswith("/environments/production"):
            if configured is None:
                raise HubApplicationError(
                    "provider_resource_not_found", "GitHub resource was not found", kind="not_found"
                )
            return configured
        if method == "PUT" and path.endswith("/environments/production"):
            configured = {
                "protection_rules": [
                    {
                        "type": "required_reviewers",
                        "prevent_self_review": json["prevent_self_review"],
                        "reviewers": [
                            {"type": row["type"], "reviewer": {"id": row["id"]}}
                            for row in json["reviewers"]
                        ],
                    }
                ]
            }
            return {}
        if path.endswith("/secrets/public-key"):
            return {"key_id": "key-1", "key": public_key}
        return {}

    monkeypatch.setattr(adapter.client, "request", request)
    environment = GitHubDeploymentEnvironment(
        name="production",
        required_reviewer_ids=(1234,),
        secrets=(GitHubEnvironmentSecret("DEPLOY_SSH_PRIVATE_KEY", "private-key"),),
    )

    asyncio.run(
        adapter.configure_deployment_environment(
            GitHubInstallation(installation_id=456), "owner/repo", environment
        )
    )

    environment_write = next(
        item for item in requests if item[0] == "PUT" and "/environments/" in item[1]
    )
    assert environment_write[2] == {
        "wait_timer": 0,
        "prevent_self_review": True,
        "reviewers": [{"type": "User", "id": 1234}],
    }
    secret_write = next(item for item in requests if item[0] == "PUT" and "/secrets/" in item[1])
    encrypted_value = base64.b64decode(secret_write[2]["encrypted_value"])
    assert SealedBox(secret_key).decrypt(encrypted_value) == b"private-key"
    assert "private-key" not in repr(requests)


def test_github_deployment_environment_preserves_existing_review_and_branch_protection(
    monkeypatch,
):
    client = GitHubClient()
    adapter = GitHubDelivery(client)
    secret_key = PrivateKey.generate()
    public_key = base64.b64encode(bytes(secret_key.public_key)).decode("ascii")
    requests = []
    existing = {
        "protection_rules": [
            {"type": "wait_timer", "wait_timer": 15},
            {
                "type": "required_reviewers",
                "prevent_self_review": False,
                "reviewers": [
                    {"type": "User", "reviewer": {"id": 10}},
                    {"type": "Team", "reviewer": {"id": 20}},
                ],
            },
        ],
        "deployment_branch_policy": {"protected_branches": True, "custom_branch_policies": False},
    }
    configured = None

    async def request(credential, method, path, *, params=None, json=None, expected=None):
        nonlocal configured
        requests.append((method, path, json))
        if method == "GET" and path.endswith("/environments/production"):
            return existing if configured is None else configured
        if method == "PUT" and path.endswith("/environments/production"):
            configured = {
                **existing,
                "protection_rules": [
                    {"type": "wait_timer", "wait_timer": json["wait_timer"]},
                    {
                        "type": "required_reviewers",
                        "prevent_self_review": json["prevent_self_review"],
                        "reviewers": [
                            {"type": row["type"], "reviewer": {"id": row["id"]}}
                            for row in json["reviewers"]
                        ],
                    },
                ],
            }
            return {}
        if path.endswith("/secrets/public-key"):
            return {"key_id": "key-1", "key": public_key}
        return {}

    monkeypatch.setattr(adapter.client, "request", request)
    environment = GitHubDeploymentEnvironment(
        name="production",
        required_reviewer_ids=(30,),
        secrets=(GitHubEnvironmentSecret("DEPLOY_SSH_PRIVATE_KEY", "private-key"),),
    )

    asyncio.run(
        adapter.configure_deployment_environment(
            GitHubInstallation(installation_id=456), "owner/repo", environment
        )
    )

    environment_write = next(
        item for item in requests if item[0] == "PUT" and "/environments/" in item[1]
    )
    assert environment_write[2] == {
        "wait_timer": 15,
        "prevent_self_review": True,
        "reviewers": [
            {"type": "User", "id": 10},
            {"type": "Team", "id": 20},
            {"type": "User", "id": 30},
        ],
        "deployment_branch_policy": {"protected_branches": True, "custom_branch_policies": False},
    }


def test_github_deployment_environment_fails_closed_when_reviewers_are_not_enforced(monkeypatch):
    client = GitHubClient()
    adapter = GitHubDelivery(client)
    requests = []

    async def request(credential, method, path, *, params=None, json=None, expected=None):
        requests.append((method, path))
        if method == "GET" and path.endswith("/environments/production"):
            return {"protection_rules": []}
        return {}

    monkeypatch.setattr(adapter.client, "request", request)
    environment = GitHubDeploymentEnvironment(
        name="production",
        required_reviewer_ids=(1234,),
        secrets=(GitHubEnvironmentSecret("DEPLOY_SSH_PRIVATE_KEY", "private-key"),),
    )

    with pytest.raises(HubApplicationError) as error:
        asyncio.run(
            adapter.configure_deployment_environment(
                GitHubInstallation(installation_id=456), "owner/repo", environment
            )
        )

    assert error.value.code == "deployment_environment_protection_unavailable"
    assert not any(path.endswith("/secrets/public-key") for _, path in requests)


def test_github_deployment_environment_secret_removal_is_idempotent(monkeypatch):
    client = GitHubClient()
    adapter = GitHubDelivery(client)
    requests = []

    async def request(credential, method, path, *, params=None, json=None, expected=None):
        requests.append((method, path, expected))
        return {}

    monkeypatch.setattr(adapter.client, "request", request)
    asyncio.run(
        adapter.delete_deployment_environment_secret(
            GitHubInstallation(installation_id=456),
            "owner/repo",
            "production",
            "DEPLOY_SSH_PRIVATE_KEY",
        )
    )

    assert requests == [
        (
            "DELETE",
            "/repos/owner/repo/environments/production/secrets/DEPLOY_SSH_PRIVATE_KEY",
            {204, 404},
        )
    ]
