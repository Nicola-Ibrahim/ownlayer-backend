"""HTTP contract tests for platform resource request and read routes."""

import asyncio
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from dishka import Provider, Scope, make_async_container, provide
from dishka.integrations.fastapi import FastapiProvider
from fastapi.testclient import TestClient
from pydantic import ValidationError

from api.app import create_app
from api.hub.resources.schemas import ResourceRequest
from api.settings.config import BrowserCookiePolicy
from backend_core.authorization.contracts import RequestCredentials
from backend_core.result import Result
from hub.application.projects.create_environment import (
    CreateProjectEnvironmentCommand,
    ProjectEnvironmentCreated,
)
from hub.application.projects.get_project import (
    GetProjectQuery,
    GetProjectResult,
    ProjectEnvironmentResult,
)
from hub.application.projects.get_project_summary import (
    GetProjectSummaryQuery,
    GetProjectSummaryResult,
)
from hub.application.projects.list_projects import (
    ListProjectsQuery,
    ListProjectsResult,
)
from hub.application.projects.update_environment_policy import (
    EnvironmentPolicyUpdated,
    UpdateEnvironmentPolicyCommand,
)
from hub.application.resources.get_database_connection import (
    DatabaseConnection,
    GetDatabaseConnectionQuery,
)
from hub.application.resources.get_resource import (
    GetResourceQuery,
    GetResourceResult,
    ResourceOperationReference,
)
from hub.application.resources.get_resource_operation import (
    GetResourceOperationQuery,
    GetResourceOperationResult,
    OperationProgressReader,
)
from hub.application.resources.get_virtual_machine_endpoint import (
    GetVirtualMachineEndpointQuery,
    VirtualMachineEndpointResult,
)
from hub.application.resources.list_resources import ListResourcesQuery, ListResourcesResult
from hub.application.resources.request_resource_provisioning import (  # noqa: E501
    AcceptedResourceRequest,
    RequestResourceProvisioningCommand,
)
from hub.application.shared.errors import HubApplicationError
from hub.infra.facade import HubFacade
from identity.application.interfaces.session_tokens import SessionTokenVerifier
from identity.domain.errors import AuthenticationRejected

PROJECT_ID = UUID("11111111-1111-4111-8111-111111111111")
ENVIRONMENT_ID = UUID("22222222-2222-4222-8222-222222222222")
RESOURCE_ID = UUID("33333333-3333-4333-8333-333333333333")
OPERATION_ID = UUID("44444444-4444-4444-8444-444444444444")
OWNER_ID = UUID("55555555-5555-4555-8555-555555555555")
TOKEN = "private-session"
NOW = datetime(2026, 1, 2, 3, 4, tzinfo=UTC)


def browser_headers(**extra):
    return {
        "Cookie": f"devops_session={TOKEN}",
        "Origin": "http://localhost:3000",
        "X-CSRF-Token": "valid-csrf",
        **extra,
    }


def _request_payload() -> dict[str, object]:
    return {
        "environment_id": str(ENVIRONMENT_ID),
        "version": "16",
        "display_name": "feature-db",
        "template_id": "postgres",
        "target_id": "local",
        "size_id": "small",
        "ttl_seconds": 1800,
    }


def test_resource_request_accepts_catalog_pinned_vm_image_versions() -> None:
    request = ResourceRequest(
        **(
            _request_payload()
            | {
                "version": "al2023-2026.01",
                "template_id": "virtual-machine",
                "target_id": "aws-ec2",
                "size_id": "t3.small",
            }
        )
    )

    assert request.version == "al2023-2026.01"
    with pytest.raises(ValidationError):
        ResourceRequest(**(_request_payload() | {"version": "al2023/$latest"}))


class FakePlatformQueries:
    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.errors: dict[str, Exception] = {}
        self.subscription_calls = 0

    def _authorize(self, actor_id) -> None:
        if actor_id != OWNER_ID:
            raise AuthenticationRejected()

    def _raise_error(self, route: str) -> None:
        error = self.errors.get(route)
        if error is not None:
            raise error

    async def request_resource(self, actor_id, project_id, command, key) -> AcceptedResourceRequest:
        self._authorize(actor_id)
        self._raise_error("request")
        self.calls.append(("request_resource", actor_id, project_id, command, key))
        return AcceptedResourceRequest(
            resource_id=RESOURCE_ID, operation_id=OPERATION_ID, status="pending"
        )

    async def projects(self, actor_id):
        self._authorize(actor_id)
        self.calls.append(("projects", actor_id))
        return ListProjectsResult(
            items=tuple(
                self._project_details(project_id) for project_id in (PROJECT_ID, ENVIRONMENT_ID)
            ),
            has_more=False,
        )

    async def project(self, actor_id, project_id) -> GetProjectResult:
        self._authorize(actor_id)
        self._raise_error("project")
        self.calls.append(("project", actor_id, project_id))
        summary = self._project_details(project_id)
        return GetProjectResult(
            project_id=summary.project_id,
            organization_id=summary.organization_id,
            name=summary.name,
            environments=tuple(
                ProjectEnvironmentResult(
                    id=item.id, name=item.name, maximum_lifetime_seconds=86_400
                )
                for item in summary.environments
            ),
        )

    @staticmethod
    def _project_details(project_id):
        return GetProjectResult(
            project_id=project_id,
            organization_id=uuid4(),
            name="demo",
            environments=(
                ProjectEnvironmentResult(
                    id=ENVIRONMENT_ID, name="dev", maximum_lifetime_seconds=86_400
                ),
            ),
        )

    async def resources(self, actor_id, project_id, after, limit) -> ListResourcesResult:
        self._authorize(actor_id)
        self._raise_error("resources")
        self.calls.append(("resources", actor_id, project_id, after, limit))
        resource = self._resource()
        return ListResourcesResult(items=(resource,))

    async def resource(self, actor_id, project_id, resource_id) -> GetResourceResult:
        self._authorize(actor_id)
        self._raise_error("resource")
        self.calls.append(("resource", actor_id, project_id, resource_id))
        return self._resource()

    async def operation(self, actor_id, operation_id) -> GetResourceOperationResult:
        self._authorize(actor_id)
        self._raise_error("operation")
        self.calls.append(("operation", actor_id, operation_id))
        return GetResourceOperationResult(
            id=OPERATION_ID,
            resource_id=RESOURCE_ID,
            action="provision",
            status="pending",
            attempts=0,
            next_attempt_at=NOW,
            error_code=None,
        )

    async def connection(self, actor_id, project_id, resource_id) -> DatabaseConnection:
        self._authorize(actor_id)
        self.calls.append(("connection", actor_id, project_id, resource_id))
        return DatabaseConnection(
            connection_string="postgresql://test:secret@db.example:5432/app",
            host="db.example",
            port=5432,
            database="app",
            user="test",
            instructions="Connect securely.",
        )

    @staticmethod
    def _resource() -> GetResourceResult:
        return GetResourceResult(
            id=RESOURCE_ID,
            project_id=PROJECT_ID,
            owner_id=OWNER_ID,
            environment_id=ENVIRONMENT_ID,
            display_name="feature-db",
            template_id="postgres",
            target_id="local",
            size_id="small",
            desired_state="running",
            status="pending",
            revision=1,
            created_at=NOW,
            expires_at=NOW + timedelta(hours=1),
            failure_code=None,
        )

    async def execute(self, command):
        if isinstance(command, CreateProjectEnvironmentCommand):
            self.calls.append(("create_project_environment", OWNER_ID, command))
            return Result.ok(
                ProjectEnvironmentCreated(
                    project_id=command.project_id,
                    environment_id=ENVIRONMENT_ID,
                    name=command.name,
                    lifetime=command.lifetime,
                    maximum_lifetime_seconds=command.maximum_lifetime_seconds,
                )
            )
        if isinstance(command, UpdateEnvironmentPolicyCommand):
            self._raise_error("update_environment_policy")
            self.calls.append(("update_environment_policy", OWNER_ID, command))
            return Result.ok(
                EnvironmentPolicyUpdated(
                    project_id=command.project_id,
                    environment_id=command.environment_id,
                    lifetime=command.lifetime,
                    maximum_lifetime_seconds=command.maximum_lifetime_seconds,
                )
            )
        assert isinstance(command, RequestResourceProvisioningCommand)
        result = await self.request_resource(
            OWNER_ID, command.project_id, command.request, command.idempotency_key
        )
        return Result.ok(result)

    async def query(self, query):
        if isinstance(query, ListProjectsQuery):
            return Result.ok(await self.projects(OWNER_ID))
        if isinstance(query, GetProjectQuery):
            return Result.ok(await self.project(OWNER_ID, query.project_id))
        if isinstance(query, GetProjectSummaryQuery):
            return Result.ok(
                GetProjectSummaryResult(
                    project=await self.project(OWNER_ID, query.project_id),
                    services=(),
                    onboarding=None,
                )
            )
        if isinstance(query, ListResourcesQuery):
            return Result.ok(
                await self.resources(OWNER_ID, query.project_id, query.after, query.limit)
            )
        if isinstance(query, GetResourceQuery):
            return Result.ok(await self.resource(OWNER_ID, query.project_id, query.resource_id))
        if isinstance(query, GetResourceOperationQuery):
            return Result.ok(await self.operation(OWNER_ID, query.operation_id))
        if isinstance(query, GetDatabaseConnectionQuery):
            return Result.ok(await self.connection(OWNER_ID, query.project_id, query.resource_id))
        if isinstance(query, GetVirtualMachineEndpointQuery):
            return Result.ok(
                VirtualMachineEndpointResult(
                    host="vm.example",
                    port=2222,
                    expires_at=NOW + timedelta(hours=1),
                    instructions="Use the approved private network.",
                )
            )
        raise AssertionError(type(query))

    async def updates(self, project_id, operation_id):
        self.subscription_calls += 1
        while True:
            await asyncio.sleep(1.0)
            result = await self.query(
                GetResourceOperationQuery(project_id=project_id, operation_id=operation_id)
            )
            if result.is_fail:
                yield result
                return
            yield Result.ok(result.value)


class ApiOnlyPlatformProvider(Provider):
    @provide(scope=Scope.REQUEST)
    def credentials(self) -> RequestCredentials:
        return RequestCredentials()

    @provide(scope=Scope.APP)
    def token_verifier(self) -> SessionTokenVerifier:
        class Verifier:
            def principal(self, _token):
                return OWNER_ID, uuid4()

        return Verifier()

    def __init__(self, queries: FakePlatformQueries) -> None:
        super().__init__()
        self.queries = queries

    @provide(scope=Scope.REQUEST)
    def platform_queries(
        self,
    ) -> HubFacade:
        return self.queries

    @provide(scope=Scope.REQUEST)
    def operation_progress_reader(self) -> OperationProgressReader:
        return self.queries  # type: ignore[return-value]

    @provide(scope=Scope.APP)
    def cookie_policy(self) -> BrowserCookiePolicy:
        return BrowserCookiePolicy(False)


def _client(queries: FakePlatformQueries) -> tuple[TestClient, object]:
    container = make_async_container(ApiOnlyPlatformProvider(queries), FastapiProvider())
    return TestClient(create_app(container=container)), container


def test_request_resource_returns_accepted_operation_and_forwards_private_inputs():
    queries = FakePlatformQueries()
    client, container = _client(queries)
    key = "feature-branch:42"
    try:
        with client:
            response = client.post(
                f"/api/v1/projects/{PROJECT_ID}/resources",
                headers=browser_headers(**{"Idempotency-Key": key}),
                json=_request_payload(),
            )

        assert response.status_code == 202
        status_url = f"/api/v1/projects/{PROJECT_ID}/resource-operations/{OPERATION_ID}"
        events_url = f"{status_url}/events"
        assert response.headers["location"] == status_url
        assert response.json() == {
            "resource_id": str(RESOURCE_ID),
            "operation_id": str(OPERATION_ID),
            "status": "pending",
            "status_url": status_url,
            "events_url": events_url,
            "replayed": False,
        }
        name, actor_id, project_id, command, forwarded_key = queries.calls[0]
        assert name == "request_resource"
        assert actor_id == OWNER_ID
        assert project_id == PROJECT_ID
        assert not hasattr(command, "project_id")
        assert command.environment_id == ENVIRONMENT_ID
        assert forwarded_key == key
    finally:
        asyncio.run(container.close())


@pytest.mark.parametrize(
    ("csrf_token", "status"), [("valid-csrf", 202), ("invalid-csrf", 202), (None, 401)]
)
def test_browser_provisioning_requires_csrf_header_and_origin(csrf_token, status):
    queries = FakePlatformQueries()
    client, container = _client(queries)
    headers = {
        "Origin": "http://localhost:3000",
        "Idempotency-Key": "feature-branch:42",
    }
    if csrf_token is not None:
        headers["X-CSRF-Token"] = csrf_token
    try:
        with client:
            client.cookies.set("devops_session", "private-session")
            response = client.post(
                f"/api/v1/projects/{PROJECT_ID}/resources", headers=headers, json=_request_payload()
            )
        assert response.status_code == status
        if status == 202:
            _, actor_id, project_id, _, _ = queries.calls[0]
            assert actor_id == OWNER_ID and project_id == PROJECT_ID
        else:
            assert queries.calls == []
    finally:
        asyncio.run(container.close())


@pytest.mark.parametrize(
    "headers",
    [
        browser_headers(),
        browser_headers(**{"Idempotency-Key": "invalid key"}),
    ],
)
def test_request_requires_valid_idempotency_key(headers):
    queries = FakePlatformQueries()
    client, container = _client(queries)
    try:
        with client:
            response = client.post(
                f"/api/v1/projects/{PROJECT_ID}/resources", headers=headers, json=_request_payload()
            )
        assert response.status_code == 422
        assert queries.calls == []
    finally:
        asyncio.run(container.close())


@pytest.mark.parametrize(
    "field,value",
    [
        ("owner_id", str(OWNER_ID)),
        ("image", "unapproved/image:latest"),
        ("work_reference", {"repository": "someone/else", "branch": "main"}),
    ],
)
def test_request_contract_rejects_client_selected_owner_images_and_work_references(field, value):
    payload = _request_payload()
    payload[field] = value
    with pytest.raises(ValidationError):
        ResourceRequest.model_validate(payload)


@pytest.mark.parametrize("field", ["environment_id", "version"])
def test_request_contract_requires_environment_and_version(field):
    payload = _request_payload()
    del payload[field]
    with pytest.raises(ValidationError):
        ResourceRequest.model_validate(payload)


def test_platform_read_routes_return_project_resource_page_and_operation_schemas():
    queries = FakePlatformQueries()
    client, container = _client(queries)
    headers = browser_headers()
    try:
        with client:
            projects = client.get("/api/v1/projects", headers=headers)
            project = client.get(f"/api/v1/projects/{PROJECT_ID}", headers=headers)
            project_summary = client.get(f"/api/v1/projects/{PROJECT_ID}/summary", headers=headers)
            page = client.get(f"/api/v1/projects/{PROJECT_ID}/resources?limit=10", headers=headers)
            resource = client.get(
                f"/api/v1/projects/{PROJECT_ID}/resources/{RESOURCE_ID}", headers=headers
            )
            operation = client.get(
                f"/api/v1/projects/{PROJECT_ID}/resource-operations/{OPERATION_ID}",
                headers=headers,
            )

        assert project.status_code == project_summary.status_code == 200
        assert page.status_code == resource.status_code == 200
        assert operation.status_code == projects.status_code == 200
        assert [item["project_id"] for item in projects.json()["items"]] == [
            str(PROJECT_ID),
            str(ENVIRONMENT_ID),
        ]
        assert project.json()["environments"] == [
            {
                "id": str(ENVIRONMENT_ID),
                "name": "dev",
                "lifetime": "ephemeral",
                "maximum_lifetime_seconds": 86_400,
                "customer_server_id": None,
                "domain": None,
            }
        ]
        assert project_summary.json()["project"]["project_id"] == str(PROJECT_ID)
        assert project_summary.json()["services"] == []
        assert project_summary.json()["onboarding"] is None
        assert page.json()["items"][0]["status"] == "pending"
        assert page.json()["next_cursor"] is None
        assert resource.json()["owner_id"] == str(OWNER_ID)
        assert operation.json()["status"] == "pending"
        assert not {"dsn", "password", "credentials", "ciphertext"} & set(resource.json())
        assert [call[0] for call in queries.calls] == [
            "projects",
            "project",
            "project",
            "resources",
            "resource",
            "operation",
        ]
        assert all(call[1] == OWNER_ID for call in queries.calls)
    finally:
        asyncio.run(container.close())


def test_database_connection_response_disables_caching():
    queries = FakePlatformQueries()
    client, container = _client(queries)
    try:
        with client:
            response = client.post(
                f"/api/v1/projects/{PROJECT_ID}/resources/{RESOURCE_ID}/connection",
                headers=browser_headers(),
            )

        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        assert response.json()["connection_string"].startswith("postgresql://")
    finally:
        asyncio.run(container.close())


def test_virtual_machine_endpoint_response_disables_caching():
    queries = FakePlatformQueries()
    client, container = _client(queries)
    try:
        with client:
            response = client.get(
                f"/api/v1/projects/{PROJECT_ID}/resources/{RESOURCE_ID}/endpoint",
                headers=browser_headers(),
            )

        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
    finally:
        asyncio.run(container.close())


def test_resource_detail_exposes_persisted_operation_tracking_urls(monkeypatch):
    queries = FakePlatformQueries()
    client, container = _client(queries)
    resource = queries._resource().model_copy(
        update={
            "current_operation": ResourceOperationReference(
                id=OPERATION_ID,
                status="running",
            )
        }
    )

    async def current_resource(_actor_id, _project_id, _resource_id):
        return resource

    async def current_resources(_actor_id, _project_id, _after, _limit):
        return ListResourcesResult(items=(resource,))

    monkeypatch.setattr(queries, "resource", current_resource)
    monkeypatch.setattr(queries, "resources", current_resources)
    try:
        with client:
            response = client.get(
                f"/api/v1/projects/{PROJECT_ID}/resources/{RESOURCE_ID}",
                headers=browser_headers(),
            )
            page = client.get(f"/api/v1/projects/{PROJECT_ID}/resources", headers=browser_headers())
        assert response.status_code == 200
        assert response.json()["current_operation"] == {
            "id": str(OPERATION_ID),
            "status": "running",
            "status_url": f"/api/v1/projects/{PROJECT_ID}/resource-operations/{OPERATION_ID}",
            "events_url": (
                f"/api/v1/projects/{PROJECT_ID}/resource-operations/{OPERATION_ID}/events"
            ),
        }
        assert page.status_code == 200
        assert page.json()["items"][0]["current_operation"] == response.json()["current_operation"]
    finally:
        asyncio.run(container.close())


def test_project_environment_lifetime_policy_route_is_authenticated_and_typed():
    queries = FakePlatformQueries()
    client, container = _client(queries)
    try:
        with client:
            response = client.put(
                f"/api/v1/projects/{PROJECT_ID}/environments/{ENVIRONMENT_ID}/policy",
                headers=browser_headers(),
                json={"maximum_lifetime_seconds": 3600},
            )
            invalid = client.put(
                f"/api/v1/projects/{PROJECT_ID}/environments/{ENVIRONMENT_ID}/policy",
                headers=browser_headers(),
                json={"maximum_lifetime_seconds": 2_592_001},
            )
            persistent = client.put(
                f"/api/v1/projects/{PROJECT_ID}/environments/{ENVIRONMENT_ID}/policy",
                headers=browser_headers(),
                json={"lifetime": "persistent"},
            )
            conflicting_policy = client.put(
                f"/api/v1/projects/{PROJECT_ID}/environments/{ENVIRONMENT_ID}/policy",
                headers=browser_headers(),
                json={"lifetime": "persistent", "maximum_lifetime_seconds": 3600},
            )

        assert response.status_code == 200
        assert response.json() == {
            "project_id": str(PROJECT_ID),
            "environment_id": str(ENVIRONMENT_ID),
            "lifetime": "ephemeral",
            "maximum_lifetime_seconds": 3600,
        }
        assert invalid.status_code == 422
        assert persistent.status_code == 200
        assert persistent.json()["lifetime"] == "persistent"
        assert persistent.json()["maximum_lifetime_seconds"] is None
        assert conflicting_policy.status_code == 422
        assert len(queries.calls) == 2
        assert queries.calls[0][0] == "update_environment_policy"
        assert isinstance(queries.calls[0][2], UpdateEnvironmentPolicyCommand)
        assert queries.calls[1][2].lifetime == "persistent"
    finally:
        asyncio.run(container.close())


def test_customer_can_create_persistent_project_environment():
    queries = FakePlatformQueries()
    client, container = _client(queries)
    try:
        with client:
            response = client.post(
                f"/api/v1/projects/{PROJECT_ID}/environments",
                headers=browser_headers(),
                json={"name": "production", "lifetime": "persistent"},
            )

        assert response.status_code == 201
        assert response.json() == {
            "id": str(ENVIRONMENT_ID),
            "name": "production",
            "lifetime": "persistent",
            "maximum_lifetime_seconds": None,
            "customer_server_id": None,
            "domain": None,
        }
        assert queries.calls[0][0] == "create_project_environment"
        assert queries.calls[0][2].project_id == PROJECT_ID
    finally:
        asyncio.run(container.close())


def test_operation_events_stream_committed_snapshots_then_terminal_without_open_transaction(
    monkeypatch,
):
    queries = FakePlatformQueries()
    statuses = iter(("running", "running", "succeeded"))
    transaction_open = False

    async def operation(actor_id, operation_id):
        nonlocal transaction_open
        transaction_open = True
        queries._authorize(actor_id)
        queries.calls.append(("operation", actor_id, operation_id))
        result = GetResourceOperationResult(
            id=OPERATION_ID,
            resource_id=RESOURCE_ID,
            action="provision",
            status=next(statuses),
            attempts=1,
            next_attempt_at=NOW,
            error_code=None,
        )
        transaction_open = False
        return result

    queries.operation = operation

    async def sleep(_delay):
        assert transaction_open is False

    monkeypatch.setattr("tests.unit.test_request_api.asyncio.sleep", sleep)
    client, container = _client(queries)
    try:
        with client:
            response = client.get(
                f"/api/v1/projects/{PROJECT_ID}/resource-operations/{OPERATION_ID}/events",
                headers=browser_headers(),
            )

        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        assert "event: operation.snapshot" in response.text
        assert "event: operation.terminal" in response.text
        assert response.text.count("id: ") == 2
        assert ": keep-alive" not in response.text
        assert len(queries.calls) == 3
        assert queries.subscription_calls == 1
    finally:
        asyncio.run(container.close())


def test_browser_project_list_preserves_all_memberships() -> None:
    queries = FakePlatformQueries()
    client, container = _client(queries)
    try:
        with client:
            client.cookies.set("devops_session", "private-session")
            response = client.get("/api/v1/projects")
        assert response.status_code == 200
        assert {item["project_id"] for item in response.json()["items"]} == {
            str(PROJECT_ID),
            str(ENVIRONMENT_ID),
        }
        assert queries.calls == [("projects", OWNER_ID)]
    finally:
        asyncio.run(container.close())


@pytest.mark.parametrize("authorization", ["Bearer invalid", "Basic invalid"])
def test_platform_routes_reject_authorization_headers(authorization):
    queries = FakePlatformQueries()
    client, container = _client(queries)
    headers = {"Authorization": authorization}
    try:
        with client:
            response = client.get(f"/api/v1/projects/{PROJECT_ID}", headers=headers)
        assert response.status_code == 401
        assert "www-authenticate" not in response.headers
        assert response.headers["cache-control"] == "no-store"
        assert response.json()["request_id"] == response.headers["x-request-id"]
    finally:
        asyncio.run(container.close())


@pytest.mark.parametrize(
    "route,error,status",
    [
        (
            "request",
            HubApplicationError(
                "idempotency_conflict", "Request conflicts with prior state", kind="conflict"
            ),
            409,
        ),
        (
            "project",
            HubApplicationError("not_found", "Resource or project not found", kind="not_found"),
            404,
        ),
    ],
)
def test_expected_platform_errors_are_sanitized_correlated_and_uncacheable(route, error, status):
    queries = FakePlatformQueries()
    queries.errors[route] = error
    client, container = _client(queries)
    try:
        with client:
            if route == "request":
                response = client.post(
                    f"/api/v1/projects/{PROJECT_ID}/resources",
                    headers=browser_headers(**{"Idempotency-Key": "key-1"}),
                    json=_request_payload(),
                )
            else:
                response = client.get(f"/api/v1/projects/{PROJECT_ID}", headers=browser_headers())
        assert response.status_code == status
        assert response.headers["cache-control"] == "no-store"
        assert response.json()["request_id"] == response.headers["x-request-id"]
        assert response.json()["code"] == error.code
        assert "SELECT" not in response.text
        assert "password" not in response.text
    finally:
        asyncio.run(container.close())


def test_resource_collection_pagination_is_bounded_by_http_contract():
    queries = FakePlatformQueries()
    client, container = _client(queries)
    try:
        with client:
            response = client.get(
                f"/api/v1/projects/{PROJECT_ID}/resources?limit=101",
                headers=browser_headers(),
            )
        assert response.status_code == 422
        assert queries.calls == []
    finally:
        asyncio.run(container.close())


def test_resource_collection_uses_lookahead_and_cursor_round_trip(monkeypatch):
    queries = FakePlatformQueries()
    client, container = _client(queries)
    headers = browser_headers()
    path = f"/api/v1/projects/{PROJECT_ID}/resources"
    first = queries._resource()
    second = first.model_copy(update={"id": UUID(int=RESOURCE_ID.int + 1)})

    async def resources(actor_id, project_id, after, limit):
        rows = (first, second)
        return ListResourcesResult(
            items=tuple(row for row in rows if after is None or row.id > after)
        )

    monkeypatch.setattr(queries, "resources", resources)
    try:
        with client:
            response = client.get(path, headers=headers, params={"limit": 1})
            assert response.status_code == 200
            first_page = response.json()
            assert [item["id"] for item in first_page["items"]] == [str(first.id)]
            cursor = first_page["next_cursor"]
            assert cursor
            response = client.get(path, headers=headers, params={"limit": 1, "cursor": cursor})
            assert response.status_code == 200
            last_page = response.json()
            assert [item["id"] for item in last_page["items"]] == [str(second.id)]
            assert last_page["next_cursor"] is None
    finally:
        asyncio.run(container.close())


if __name__ == "__main__":
    pytest.main([__file__])
