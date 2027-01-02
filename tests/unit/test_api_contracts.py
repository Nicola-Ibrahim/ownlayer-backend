import asyncio
import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from dishka import Provider, Scope, make_async_container, provide
from dishka.integrations.fastapi import FastapiProvider
from fastapi import Query
from fastapi.testclient import TestClient
from pydantic import ValidationError

from api.app import create_app
from api.health.readiness import ReadinessProbe
from api.hub.resources.schemas import RenewRequest, ResourceRequest, ResourceView
from api.settings.config import APISettings, BrowserCookiePolicy, get_api_settings
from backend_core.authorization.contracts import (
    AuthorizationDecision,
    AuthorizationDecisionPort,
    RequestCredentials,
)
from backend_core.result import Result
from backend_settings import BackendSettings
from hub.application.resources.catalog import (
    ApprovedResourceCatalog,
)
from hub.application.resources.list_catalog import ListCatalogHandler, ListCatalogQuery
from hub.infra.facade import HubFacade
from identity.application.interfaces.session_tokens import SessionTokenVerifier
from identity.application.profile.get_profile import GetProfileQuery, GetProfileResult
from identity.infra.facade import IdentityFacade
from identity.infra.security.opaque_secrets import token_digest
from shared.db.settings import DatabaseSettings


class AllowAuthorization:
    async def evaluate(self, request):
        return AuthorizationDecision(True, "unit-test")


def settings():
    return (
        BackendSettings(token_pepper="unit-test-pepper-" * 3),
        DatabaseSettings(
            database_url="postgresql+psycopg://localhost:1/devops_hub_test",
            database_connect_timeout=1,
        ),
    )


def configured_app(*, api_settings=None, customer_terraform_enabled=False):
    backend_settings, database_settings = settings()
    backend_settings = backend_settings.model_copy(
        update={"terraform_execution_enabled": customer_terraform_enabled}
    )
    return create_app(
        backend_settings,
        database_settings=database_settings,
        api_settings=api_settings,
    )


def test_liveness_and_openapi_do_not_connect_or_migrate():
    with TestClient(configured_app()) as client:
        assert client.get("/health/live").json() == {"status": "alive"}
        spec = client.get("/openapi.json").json()
        assert "/api/v1/me" not in spec["paths"]
        assert "/api/v1/me/tokens" not in spec["paths"]
        assert "HTTPBearer" not in spec["components"].get("securitySchemes", {})
        assert spec["components"]["securitySchemes"]["BrowserSession"] == {
            "type": "apiKey",
            "in": "cookie",
            "name": "devops_session",
        }
        assert spec["paths"]["/api/v1/me/profile"]["get"]["security"] == [{"BrowserSession": []}]
        assert spec["paths"]["/api/v1/auth/login"]["post"].get("security") is None
        assert spec["paths"]["/api/v1/auth/beta-invitations/accept"]["post"].get("security") is None
        assert spec["paths"]["/api/v1/webhooks/github"]["post"].get("security") is None
        assert spec["paths"]["/health/ready"]["get"].get("security") is None
        server_registration = spec["paths"]["/api/v1/organizations/{organization_id}/servers"][
            "post"
        ]
        request_schema = server_registration["requestBody"]["content"]["application/json"][
            "schema"
        ]["$ref"].rsplit("/", 1)[-1]
        response_schema = server_registration["responses"]["201"]["content"]["application/json"][
            "schema"
        ]["$ref"].rsplit("/", 1)[-1]
        assert spec["components"]["schemas"][request_schema]["properties"]["private_key"][
            "writeOnly"
        ]
        assert (
            spec["components"]["schemas"][request_schema]["properties"]["private_key"]["maxLength"]
            == 16_384
        )
        assert "private_key" not in spec["components"]["schemas"][response_schema]["properties"]
        verification_path = (
            "/api/v1/organizations/{organization_id}/servers/{server_id}/verification"
        )
        assert spec["paths"][verification_path]["post"]["responses"]["202"]
        status_path = "/api/v1/organizations/{organization_id}/servers/{server_id}/verification"
        assert spec["paths"][status_path]["get"]["responses"]["200"]
        configure_path = "/api/v1/organizations/{organization_id}/servers/{server_id}/configuration"
        assert spec["paths"][configure_path]["post"]["responses"]["202"]
        configuration_path = (
            "/api/v1/organizations/{organization_id}/servers/{server_id}/configuration"
        )
        assert spec["paths"][configuration_path]["get"]["responses"]["200"]
        organization_members = spec["paths"]["/api/v1/organizations/{organization_id}/members"]
        assert organization_members["get"]["responses"]["200"]
        member_list_schema = organization_members["get"]["responses"]["200"]["content"][
            "application/json"
        ]["schema"]
        member_list_schema = spec["components"]["schemas"][
            member_list_schema["$ref"].rsplit("/", 1)[-1]
        ]
        assert member_list_schema["type"] == "object"
        assert "items" in member_list_schema["properties"]
        assert "next_cursor" in member_list_schema["properties"]
        ownership_transfer = spec["paths"][
            "/api/v1/organizations/{organization_id}/ownership/transfer"
        ]
        assert ownership_transfer["post"]["responses"]["200"]
        assert spec["paths"]["/api/v1/projects/{project_id}/resources"]["post"]["responses"]["202"]
        build_path = "/api/v1/projects/{project_id}/builds"
        build_request_ref = spec["paths"][build_path]["post"]["requestBody"]["content"][
            "application/json"
        ]["schema"]["$ref"].rsplit("/", 1)[-1]
        assert "service_id" in spec["components"]["schemas"][build_request_ref]["properties"]
        build_path_view = "/api/v1/projects/{project_id}/builds/{build_id}"
        build_response_ref = spec["paths"][build_path_view]["get"]["responses"]["200"]["content"][
            "application/json"
        ]["schema"]["$ref"].rsplit("/", 1)[-1]
        assert (
            "service_configuration_revision"
            in spec["components"]["schemas"][build_response_ref]["properties"]
        )
        build_response_fields = spec["components"]["schemas"][build_response_ref]["properties"]
        assert {
            "execution_strategy",
            "external_cancellation_pending",
        }.issubset(build_response_fields)
        assert "external_workflow_run_id" not in build_response_fields
        workflow_run_path = (
            "/api/v1/projects/{project_id}/repositories/{repository_id}/workflow-runs/{run_id}"
        )
        workflow_run_ref = spec["paths"][workflow_run_path]["get"]["responses"]["200"]["content"][
            "application/json"
        ]["schema"]["$ref"].rsplit("/", 1)[-1]
        workflow_run_fields = spec["components"]["schemas"][workflow_run_ref]["properties"]
        assert {"operation_id", "build_id"}.issubset(workflow_run_fields)
        assert (
            "/api/v1/projects/{project_id}/repositories/{repository_id}/workflows/{workflow_id}/dispatch"
            not in spec["paths"]
        )
        assert (
            "/api/v1/projects/{project_id}/repositories/{repository_id}/workflow-runs/{run_id}/retry"
            not in spec["paths"]
        )
        assert (
            "/api/v1/projects/{project_id}/repositories/{repository_id}/workflow-runs/{run_id}/cancel"
            not in spec["paths"]
        )
        provider_deployments_path = (
            "/api/v1/projects/{project_id}/repositories/{repository_id}/provider-deployments"
        )
        provider_deployment_ref = spec["paths"][provider_deployments_path]["get"]["responses"][
            "200"
        ]["content"]["application/json"]["schema"]["$ref"].rsplit("/", 1)[-1]
        provider_deployment_schema = spec["components"]["schemas"][provider_deployment_ref]
        assert "next_cursor" in provider_deployment_schema["properties"]
        provider_deployment_item_ref = provider_deployment_schema["properties"]["items"]["items"][
            "$ref"
        ].rsplit("/", 1)[-1]
        deployment_reference_ref = spec["components"]["schemas"][provider_deployment_item_ref][
            "properties"
        ]["developers_hub"]["anyOf"][0]["$ref"].rsplit("/", 1)[-1]
        assert (
            "workflow_run_id"
            in spec["components"]["schemas"][deployment_reference_ref]["properties"]
        )
        onboarding_status_path = "/api/v1/projects/{project_id}/onboarding/configuration"
        assert spec["paths"][onboarding_status_path]["get"]["responses"]["200"]
        assert spec["paths"][onboarding_status_path]["post"]["responses"]["202"]
        assert spec["paths"]["/api/v1/projects/{project_id}/onboarding/configuration/accept"][
            "post"
        ]["responses"]["200"]
        source_import_path = (
            "/api/v1/projects/{project_id}/connectors/{connector_id}/source-import/review"
        )
        source_import_operation = spec["paths"][source_import_path]["post"]
        assert source_import_operation["responses"]["200"]
        assert source_import_operation["requestBody"]["content"]["application/zip"]["schema"] == {
            "type": "string",
            "format": "binary",
        }
        publish_path = (
            "/api/v1/projects/{project_id}/connectors/{connector_id}/source-import/publish"
        )
        publish_operation = spec["paths"][publish_path]["post"]
        assert publish_operation["responses"]["202"]
        assert publish_operation["requestBody"]["content"]["application/zip"]["schema"] == {
            "type": "string",
            "format": "binary",
        }
        assert {parameter["name"] for parameter in publish_operation["parameters"]} >= {
            "archive_sha256",
            "repository_name",
            "exclude_path",
            "approve_warning_path",
        }
        assert spec["paths"]["/api/v1/projects/{project_id}/repositories/create-private"]["post"][
            "responses"
        ]["202"]
        assert spec["paths"]["/api/v1/projects/{project_id}/hosting-blueprints"]["get"][
            "responses"
        ]["200"]
        assert spec["paths"]["/api/v1/projects/{project_id}/onboarding"]["get"]["responses"]["200"]
        assert spec["paths"]["/api/v1/projects/{project_id}/onboarding/blueprint"]["put"][
            "responses"
        ]["200"]
        disconnect_delivery_path = "/api/v1/projects/{project_id}/onboarding/delivery"
        assert spec["paths"][disconnect_delivery_path]["delete"]["responses"]["202"]
        service_schema = spec["components"]["schemas"]["ServiceResult"]["properties"]
        assert "active_releases" in service_schema
        assert spec["paths"]["/api/v1/projects/{project_id}/builds/{build_id}/events"]["get"][
            "responses"
        ]["200"]["content"]["text/event-stream"]
        assert spec["paths"]["/api/v1/projects/{project_id}/deployments/{deployment_id}/events"][
            "get"
        ]["responses"]["200"]["content"]["text/event-stream"]
        assert (
            spec["paths"]["/api/v1/projects/{project_id}/resources"]["post"]["responses"]["202"][
                "headers"
            ]["Location"]["schema"]["type"]
            == "string"
        )
        assert "Location" not in spec["paths"]["/api/v1/projects/{project_id}/resources"]["get"][
            "responses"
        ]["200"].get("headers", {})
        assert (
            "Location"
            in spec["paths"]["/api/v1/projects/{project_id}/resources/{resource_id}"]["delete"][
                "responses"
            ]["202"]["headers"]
        )
        assert client.get("/health/ready").status_code == 503


def test_hub_routes_inherit_credential_processing_except_signed_webhook():
    app = configured_app()
    specification = app.openapi()
    protected_operations = (
        ("/api/v1/projects/{project_id}", "get"),
        ("/api/v1/organizations/{organization_id}/members", "get"),
        ("/api/v1/projects/{project_id}/resources", "post"),
        ("/api/v1/projects/{project_id}/builds", "post"),
    )
    for path, method in protected_operations:
        assert specification["paths"][path][method]["security"] == [{"BrowserSession": []}]
    assert specification["paths"]["/api/v1/webhooks/github"]["post"].get("security") is None


def test_async_delivery_contracts_require_idempotency_and_return_current_tracking_fields():
    specification = configured_app().openapi()
    paths = specification["paths"]

    idempotency_operations = (
        ("/api/v1/projects/{project_id}/builds", "post"),
        ("/api/v1/projects/{project_id}/builds/{build_id}/retry", "post"),
        ("/api/v1/projects/{project_id}/deployments", "post"),
        ("/api/v1/projects/{project_id}/deployments/{deployment_id}/promote", "post"),
    )
    for path, method in idempotency_operations:
        operation = paths[path][method]
        key_header = next(
            parameter
            for parameter in operation["parameters"]
            if parameter["in"] == "header" and parameter["name"].lower() == "idempotency-key"
        )
        assert key_header["required"] is True
        assert "202" in operation["responses"]
        assert "Location" in operation["responses"]["202"]["headers"]

    assert (
        "current_operation" in specification["components"]["schemas"]["ResourceView"]["properties"]
    )
    assert "replayed" in specification["components"]["schemas"]["BuildAcceptedView"]["properties"]
    assert "replayed" in specification["components"]["schemas"]["BuildActionView"]["properties"]
    assert (
        "status"
        in specification["components"]["schemas"]["PreviewEnvironmentAcceptedView"]["properties"]
    )
    persistent_schema = specification["components"]["schemas"]["PersistentDeploymentRequest"][
        "properties"
    ]
    assert {"build_id", "environment_id"} <= set(persistent_schema)
    assert not {"repository_id", "service_id"} & set(persistent_schema)

    for kind in ("verification", "configuration"):
        status_path = (
            "/api/v1/organizations/{organization_id}/servers/{server_id}/"
            f"{kind}/operations/{{operation_id}}"
        )
        events_path = f"{status_path}/events"
        legacy_events_path = (
            f"/api/v1/organizations/{{organization_id}}/servers/{{server_id}}/{kind}/events"
        )
        assert paths[status_path]["get"]["operationId"].startswith("get_server_")
        assert paths[events_path]["get"]["operationId"].startswith("stream_server_")
        assert legacy_events_path not in paths


def test_business_api_paths_have_unique_operation_ids_and_no_legacy_aliases():
    specification = configured_app().openapi()
    operations = [
        operation
        for path in specification["paths"].values()
        for operation in path.values()
        if isinstance(operation, dict) and "operationId" in operation
    ]
    operation_ids = [operation["operationId"] for operation in operations]
    assert len(operation_ids) == len(set(operation_ids))
    assert all(operation_id for operation_id in operation_ids)
    assert all(operation.get("tags") for operation in operations)
    assert any(operation_id == "list_resource_catalog" for operation_id in operation_ids)

    assert any(operation_id == "list_available_repositories" for operation_id in operation_ids)
    assert any(operation_id == "list_my_organization_invitations" for operation_id in operation_ids)

    paths = specification["paths"]
    assert paths["/api/v1/projects/{project_id}/resources"]["post"]["operationId"] == (
        "request_resource"
    )
    assert "/api/v1/resources/{resource_id}" not in paths
    assert "/api/v1/operations/{operation_id}" not in paths
    assert "/api/v1/projects/{project_id}/resources/{resource_id}" in paths
    assert "/api/v1/projects/{project_id}/resource-operations/{operation_id}" in paths
    assert "/api/v1/projects/{project_id}/builds/{build_id}" in paths
    assert "/api/v1/projects/{project_id}/deployments/{deployment_id}" in paths
    assert (
        "/api/v1/projects/{project_id}/repositories/{repository_id}/provider-deployments" in paths
    )

    paginated_paths = (
        "/api/v1/organization-invitations",
        "/api/v1/projects/{project_id}/connectors",
        "/api/v1/projects/{project_id}/connectors/{connector_id}/repositories/available",
        "/api/v1/projects/{project_id}/repositories/{repository_id}/branches",
        "/api/v1/projects/{project_id}/repositories/{repository_id}/pull-requests",
        "/api/v1/projects/{project_id}/repositories/{repository_id}/workflows",
        "/api/v1/projects/{project_id}/repositories/{repository_id}/workflow-runs",
        "/api/v1/projects/{project_id}/repositories/{repository_id}/provider-deployments",
    )
    for path in paginated_paths:
        operation = paths[path]["get"]
        parameter_names = {
            parameter["name"] for parameter in operation["parameters"] if parameter["in"] == "query"
        }
        assert {"limit", "cursor"} <= parameter_names
        response_schema = operation["responses"]["200"]["content"]["application/json"]["schema"]
        page_schema_name = response_schema["$ref"].rsplit("/", 1)[-1]
        page_properties = specification["components"]["schemas"][page_schema_name]["properties"]
        assert {"items", "next_cursor"} <= page_properties.keys()


def test_conditional_terraform_collections_have_cursor_page_contracts():
    specification = configured_app(customer_terraform_enabled=True).openapi()
    paths = specification["paths"]
    for path in (
        "/api/v1/organizations/{organization_id}/terraform-stacks",
        "/api/v1/organizations/{organization_id}/terraform-stacks/{stack_id}/runs",
    ):
        operation = paths[path]["get"]
        parameter_names = {
            parameter["name"] for parameter in operation["parameters"] if parameter["in"] == "query"
        }
        assert {"limit", "cursor"} <= parameter_names
        response_schema = operation["responses"]["200"]["content"]["application/json"]["schema"]
        page_schema_name = response_schema["$ref"].rsplit("/", 1)[-1]
        page_properties = specification["components"]["schemas"][page_schema_name]["properties"]
        assert {"items", "next_cursor"} <= page_properties.keys()

    build_request = paths["/api/v1/projects/{project_id}/builds"]["post"]
    body_schema = build_request["requestBody"]["content"]["application/json"]["schema"]
    assert body_schema["$ref"].endswith("/BuildRequest")
    build_filter = paths["/api/v1/projects/{project_id}/builds"]["get"]["parameters"]
    assert any(parameter["name"] == "repository_id" for parameter in build_filter)
    build_detail = paths["/api/v1/projects/{project_id}/builds/{build_id}"]["get"]
    assert not any(parameter["name"] == "repository_id" for parameter in build_detail["parameters"])
    deployment_detail = paths["/api/v1/projects/{project_id}/deployments/{deployment_id}"]["get"]
    assert not any(
        parameter["name"] == "repository_id" for parameter in deployment_detail["parameters"]
    )

    deployment_request = paths["/api/v1/projects/{project_id}/deployments"]["post"]
    request_schema = deployment_request["requestBody"]["content"]["application/json"]["schema"]
    assert request_schema["discriminator"]["propertyName"] == "kind"
    assert {"preview", "persistent"} == set(request_schema["discriminator"]["mapping"])

    resource_acceptance_schema = specification["components"]["schemas"]["AcceptedResourceOperation"]
    assert "operation_id" in resource_acceptance_schema["properties"]
    assert "work_id" not in resource_acceptance_schema["properties"]
    assert "work_type" not in resource_acceptance_schema["properties"]


def test_progress_stream_contracts_are_protected_and_have_accepted_links():
    app = configured_app(customer_terraform_enabled=True)
    specification = app.openapi()
    stream_paths = (
        "/api/v1/projects/{project_id}/resource-operations/{operation_id}/events",
        "/api/v1/projects/{project_id}/builds/{build_id}/events",
        "/api/v1/projects/{project_id}/deployments/{deployment_id}/events",
        "/api/v1/projects/{project_id}/source-preparations/{preparation_id}/events",
        "/api/v1/projects/{project_id}/environment-instances/{instance_id}/events",
        "/api/v1/organizations/{organization_id}/servers/{server_id}/verification/operations/{operation_id}/events",
        "/api/v1/organizations/{organization_id}/servers/{server_id}/configuration/operations/{operation_id}/events",
        "/api/v1/organizations/{organization_id}/terraform-stacks/{stack_id}/runs/{run_id}/events",
    )
    for path in stream_paths:
        operation = specification["paths"][path]["get"]
        assert operation["security"] == [{"BrowserSession": []}]
        assert "text/event-stream" in operation["responses"]["200"]["content"]
    organization_id, server_id, operation_id = uuid4(), uuid4(), uuid4()
    assert str(
        app.url_path_for(
            "stream_server_verification_events",
            organization_id=organization_id,
            server_id=server_id,
            operation_id=operation_id,
        )
    ) == (
        f"/api/v1/organizations/{organization_id}/servers/{server_id}"
        f"/verification/operations/{operation_id}/events"
    )

    accepted_paths = (
        ("/api/v1/projects/{project_id}/resources", "post", "202"),
        ("/api/v1/projects/{project_id}/builds", "post", "202"),
        ("/api/v1/projects/{project_id}/builds/{build_id}/cancel", "post", "202"),
        ("/api/v1/projects/{project_id}/builds/{build_id}/retry", "post", "202"),
        ("/api/v1/projects/{project_id}/deployments", "post", "202"),
        ("/api/v1/projects/{project_id}/deployments/{deployment_id}", "delete", "202"),
        ("/api/v1/projects/{project_id}/environment-instances/{instance_id}", "delete", "202"),
        ("/api/v1/projects/{project_id}/source-preparations", "post", "202"),
        ("/api/v1/projects/{project_id}/preview-environments", "post", "202"),
        (
            "/api/v1/organizations/{organization_id}/servers/{server_id}/verification",
            "post",
            "202",
        ),
        (
            "/api/v1/organizations/{organization_id}/servers/{server_id}/configuration",
            "post",
            "202",
        ),
        (
            "/api/v1/organizations/{organization_id}/terraform-stacks/{stack_id}/plans",
            "post",
            "202",
        ),
        (
            "/api/v1/organizations/{organization_id}/terraform-stacks/{stack_id}/runs/{run_id}/approve",
            "post",
            "202",
        ),
    )
    for path, method, status_code in accepted_paths:
        response = specification["paths"][path][method]["responses"][status_code]
        assert response["headers"]["Location"]["schema"]["type"] == "string"
        schema_ref = response["content"]["application/json"]["schema"]["$ref"]
        response_schema = specification["components"]["schemas"][schema_ref.rsplit("/", 1)[-1]]
        assert {"status_url", "events_url"}.issubset(response_schema["properties"])


def test_customer_terraform_api_is_disabled_until_execution_is_enabled():
    backend_settings, database_settings = settings()
    path = "/api/v1/organizations/{organization_id}/aws-connections"

    disabled_spec = create_app(
        backend_settings,
        database_settings=database_settings,
    ).openapi()
    assert path not in disabled_spec["paths"]

    enabled_settings = backend_settings.model_copy(update={"terraform_execution_enabled": True})
    enabled_spec = create_app(
        enabled_settings,
        database_settings=database_settings,
    ).openapi()
    assert path in enabled_spec["paths"]
    assert (
        "/api/v1/organizations/{organization_id}/terraform-stacks/{stack_id}/plans"
        in enabled_spec["paths"]
    )
    assert (
        "/api/v1/organizations/{organization_id}/terraform-stacks/{stack_id}"
        in enabled_spec["paths"]
    )
    assert (
        "delete"
        in enabled_spec["paths"][
            "/api/v1/organizations/{organization_id}/terraform-stacks/{stack_id}"
        ]
    )
    approval_path = (
        "/api/v1/organizations/{organization_id}/terraform-stacks/{stack_id}/runs/{run_id}/approve"
    )
    request_ref = enabled_spec["paths"][approval_path]["post"]["requestBody"]["content"][
        "application/json"
    ]["schema"]["$ref"].rsplit("/", 1)[-1]
    approval_schema = enabled_spec["components"]["schemas"][request_ref]
    assert "acknowledge_customer_cloud_costs" in approval_schema["required"]
    assert approval_schema["properties"]["acknowledge_customer_cloud_costs"]["const"] is True


def test_github_manual_credential_submission_contract_is_removed():
    from api.hub.source_control.repositories import schemas as repository_schemas

    assert not hasattr(repository_schemas, "ConnectProviderRequest")


def test_nginx_sends_github_webhooks_directly_to_the_backend():
    template = (
        Path(__file__).parents[2]
        / "deployment/ansible/hosting/roles/nginx/templates/app_nginx.conf.j2"
    ).read_text()

    webhook_location = template.split("location = /api/v1/webhooks/github {", 1)[1].split(
        "\n    }\n    location /", 1
    )[0]
    assert "proxy_pass http://127.0.0.1:{{ backend_api_port | default(8000) }};" in webhook_location
    assert "client_max_body_size 1m;" in webhook_location
    assert "proxy_pass http://127.0.0.1:3000;" not in webhook_location


def test_nginx_sends_progress_streams_directly_to_fastapi_without_buffering():
    template = (
        Path(__file__).parents[2]
        / "deployment/ansible/hosting/roles/nginx/templates/app_nginx.conf.j2"
    ).read_text()
    stream_location = template.split("location ~ ^/api/v1/(projects/", 1)[1].split("\n    }", 1)[0]

    for route_fragment in (
        "resource-operations/[^/]+",
        "builds/[^/]+",
        "deployments/[^/]+",
        "source-preparations/[^/]+",
        "environment-instances/[^/]+",
        "(verification|configuration)",
        "terraform-stacks/[^/]+/runs/[^/]+",
    ):
        assert route_fragment in stream_location
    assert "proxy_pass http://127.0.0.1:{{ backend_api_port | default(8000) }};" in stream_location
    assert "proxy_buffering off;" in stream_location
    assert "proxy_cache off;" in stream_location
    assert "proxy_read_timeout 31m;" in stream_location
    assert "proxy_pass http://127.0.0.1:3000;" not in stream_location


def test_api_settings_load_prefixed_environment_and_configure_fastapi(monkeypatch):
    monkeypatch.setenv("API_TITLE", "Ownlayer")
    monkeypatch.setenv("API_VERSION", "2.3.0")
    monkeypatch.setenv("API_OPENAPI_URL", "/schema.json")
    monkeypatch.setenv(
        "API_ALLOWED_ORIGINS", '["https://dashboard.example","https://preview.example"]'
    )
    monkeypatch.setenv("API_TRUSTED_HOSTS", '["testserver","api.example"]')
    get_api_settings.cache_clear()
    try:
        loaded = get_api_settings()
        assert loaded.title == "Ownlayer"
        assert loaded.version == "2.3.0"
        assert loaded.openapi_url == "/schema.json"
        assert loaded.allowed_origins == (
            "https://dashboard.example",
            "https://preview.example",
        )
        assert loaded.trusted_hosts == ("testserver", "api.example")

        app = configured_app(api_settings=loaded)
        assert app.title == loaded.title
        assert app.version == loaded.version
        assert app.openapi_url == "/schema.json"
        with TestClient(app) as client:
            response = client.options(
                "/health/live",
                headers={
                    "Origin": "https://dashboard.example",
                    "Access-Control-Request-Method": "GET",
                    "Access-Control-Request-Headers": "authorization",
                },
            )
        assert response.status_code == 200
        assert response.headers["access-control-allow-origin"] == "https://dashboard.example"
        assert response.headers["access-control-allow-credentials"] == "true"
    finally:
        get_api_settings.cache_clear()


def test_api_settings_validate_required_metadata():
    with pytest.raises(ValidationError):
        APISettings(title="")


def test_api_frontend_origin_and_environment_are_runtime_settings(monkeypatch):
    monkeypatch.setenv("API_ENVIRONMENT", "test")
    monkeypatch.setenv("API_FRONTEND_ORIGIN", "https://frontend.example")

    api_settings = APISettings()

    assert api_settings.environment == "test"
    assert api_settings.frontend_origin == "https://frontend.example"


def test_api_settings_reject_wildcard_credentials_origin():
    with pytest.raises(ValidationError):
        APISettings(allowed_origins="*")


def test_optional_empty_environment_secrets_disable_integrations(monkeypatch):
    monkeypatch.setenv("BACKEND_RESOURCE_KEY", "")
    monkeypatch.setenv("API_METRICS_TOKEN", "")

    backend_settings = BackendSettings(token_pepper="required-test-pepper-" * 2)
    api_settings = APISettings()

    assert backend_settings.resource_key is None
    assert api_settings.metrics_token is None


def test_required_empty_token_pepper_environment_still_fails(monkeypatch):
    monkeypatch.setenv("BACKEND_TOKEN_PEPPER", "")
    with pytest.raises(ValidationError):
        BackendSettings()


def test_database_settings_read_runtime_environment(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://platform:private@db.example/platform")
    monkeypatch.setenv("BACKEND_TOKEN_PEPPER", "runtime-secret-pepper-value-123456")
    monkeypatch.setenv("DATABASE_POOL_SIZE", "12")

    database_settings = DatabaseSettings()
    backend_settings = BackendSettings()

    assert database_settings.database_url.get_secret_value().startswith(
        "postgresql+psycopg://platform:private@db.example/platform"
    )
    assert database_settings.database_pool_size == 12
    assert "private" not in repr(database_settings)
    assert "runtime-secret" not in repr(backend_settings)


def test_database_settings_require_database_url_from_environment(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)

    with pytest.raises(ValidationError):
        DatabaseSettings()


@pytest.mark.parametrize("header", [None, "Bearer short", "Basic not-a-token"])
def test_missing_or_malformed_identity_fails_before_database_access(header):
    with TestClient(configured_app()) as client:
        response = client.get(
            "/api/v1/me/profile", headers={"Authorization": header} if header else {}
        )
        assert response.status_code == 401
        assert "www-authenticate" not in response.headers
        assert response.json()["request_id"] == response.headers["x-request-id"]
        assert response.headers["cache-control"] == "no-store"


def test_database_errors_do_not_echo_credentials_or_internals():
    backend_settings = BackendSettings(token_pepper="test-pepper-" * 4)
    database_settings = DatabaseSettings(
        database_url="postgresql+psycopg://private_user:private_password@localhost:1/private_db",
        database_connect_timeout=1,
    )
    from identity.infra.security.jwt import JwtSessionTokens

    now = datetime.now(UTC)
    user_id, session_id = uuid4(), uuid4()
    session = JwtSessionTokens(backend_settings.token_pepper.get_secret_value()).issue(
        str(user_id), session_id, now, now + timedelta(minutes=5)
    )
    with TestClient(create_app(backend_settings, database_settings=database_settings)) as client:
        response = client.get("/api/v1/me/profile", headers={"Cookie": f"devops_session={session}"})
        assert response.status_code == 503
        assert "private_" not in response.text
        assert "SELECT" not in response.text


def test_validation_and_unexpected_errors_are_sanitized():
    app = configured_app()

    @app.get("/test-validation")
    def validate(value: int = Query()):
        return value

    @app.get("/test-failure")
    def fail():
        raise RuntimeError("database-password-secret")

    with TestClient(app) as client:
        response = client.get("/test-validation", params={"value": "submitted-secret"})
        assert response.status_code == 422
        assert "submitted-secret" not in response.text
        response = client.get("/test-failure")
        assert response.status_code == 500
        assert "database-password-secret" not in response.text


def test_http_exception_headers_are_preserved():
    from fastapi import HTTPException

    app = configured_app()

    @app.get("/test-headers")
    def fail():
        raise HTTPException(
            status_code=405,
            headers={"Allow": "GET, POST", "WWW-Authenticate": 'Bearer realm="api"'},
        )

    with TestClient(app) as client:
        response = client.get("/test-headers")

    assert response.status_code == 405
    assert response.headers["allow"] == "GET, POST"
    assert response.headers["www-authenticate"] == 'Bearer realm="api"'


def test_unexpected_error_log_is_request_correlated_and_secret_safe(caplog):
    caplog.set_level(logging.INFO, logger="api.core.middlewares.request_boundary")
    app = configured_app()

    @app.get("/test-secret-error")
    def fail():
        raise RuntimeError("database-password-secret")

    with TestClient(app) as client:
        response = client.get("/test-secret-error")

    record = next(
        record for record in caplog.records if record.message == "Unhandled API exception"
    )
    assert record.request_id == response.headers["x-request-id"]
    assert record.exception_type == "RuntimeError"
    request_record = next(
        record for record in caplog.records if record.message == "HTTP request completed"
    )
    assert request_record.request_id == response.headers["x-request-id"]
    assert request_record.method == "GET"
    assert request_record.route == "/test-secret-error"
    assert request_record.status_code == 500
    assert request_record.duration_ms >= 0
    assert "database-password-secret" not in caplog.text


@pytest.mark.parametrize(
    "field,value", [("owner_id", str(uuid4())), ("image", "untrusted"), ("ttl_seconds", True)]
)
def test_resource_contract_rejects_owner_injection_arbitrary_image_and_boolean_ttl(field, value):
    payload = {
        "environment_id": str(uuid4()),
        "version": "16",
        "display_name": "Feature database",
        "template_id": "postgres",
        "target_id": "local",
        "size_id": "small",
        field: value,
    }
    with pytest.raises(ValidationError):
        ResourceRequest.model_validate(payload)


def test_renew_contract_requires_timezone_and_public_views_omit_secrets():
    with pytest.raises(ValidationError):
        RenewRequest(expected_revision=1, expires_at=datetime(2026, 10, 31))
    now = datetime.now(UTC)
    view = ResourceView(
        id=uuid4(),
        project_id=uuid4(),
        owner_id=uuid4(),
        environment_id=None,
        display_name="db",
        template_id="postgres",
        target_id="local",
        size_id="small",
        desired_state="running",
        status="pending",
        revision=1,
        created_at=now,
        expires_at=now + timedelta(hours=1),
    )
    assert not {"dsn", "password", "credentials", "ciphertext"} & view.model_dump().keys()


def test_config_and_token_fingerprints_do_not_expose_secrets():
    backend_settings, database_settings = settings()
    assert backend_settings.token_pepper.get_secret_value() not in repr(backend_settings)
    assert database_settings.database_url.get_secret_value() not in repr(database_settings)
    assert token_digest("token", "pepper-one") != token_digest("token", "pepper-two")
    with pytest.raises(ValidationError) as error:
        DatabaseSettings(database_url="sqlite:///secret")
        assert "sqlite:///secret" not in str(error.value)


def test_http_transport_works_with_fake_browser_application_ports():
    project = uuid4()
    user_id = uuid4()

    class Ready:
        async def inspect(self):
            return "ready"

    class FakeIdentityQuery:
        async def query(self, query):
            assert isinstance(query, GetProfileQuery)
            return Result.ok(GetProfileResult(user_id=user_id, username="alice", display_name=None))

    class FakeHubFacade:
        async def query(self, query):
            assert isinstance(query, ListCatalogQuery)
            return Result.ok(await ListCatalogHandler(ApprovedResourceCatalog()).execute(query))

    class FakeCapabilities(Provider):
        @provide(scope=Scope.REQUEST)
        def credentials(self) -> RequestCredentials:
            return RequestCredentials()

        @provide(scope=Scope.REQUEST)
        def authenticate(self) -> IdentityFacade:
            return FakeIdentityQuery()

        @provide(scope=Scope.REQUEST)
        def platform(self) -> HubFacade:
            return FakeHubFacade()

        @provide(scope=Scope.APP)
        def readiness(self) -> ReadinessProbe:
            return Ready()

        @provide(scope=Scope.APP)
        def authorization(self) -> AuthorizationDecisionPort:
            return AllowAuthorization()

        @provide(scope=Scope.APP)
        def browser_cookie_policy(self) -> BrowserCookiePolicy:
            return BrowserCookiePolicy(False)

        @provide(scope=Scope.APP)
        def session_token_verifier(self) -> SessionTokenVerifier:
            class Verifier:
                def principal(self, token: str):
                    return (user_id, uuid4()) if token == "browser-session" else None

            return Verifier()

    container = make_async_container(FakeCapabilities(), FastapiProvider())
    with TestClient(create_app(container=container)) as client:
        client.cookies.set("devops_session", "browser-session")
        headers = {"X-CSRF-Token": "csrf", "Origin": "http://localhost:3000"}
        me = client.get("/api/v1/me/profile")
        assert me.status_code == 200
        assert me.headers["cache-control"] == "no-store"
        catalog = client.get(f"/api/v1/projects/{project}/catalog", headers=headers)
        assert catalog.json()["project_id"] == str(project)
        option = catalog.json()["templates"][0]
        assert option["requestable"] is False
        assert option["unavailable_reason"] == "provider_not_enabled"
        assert option["size"]["storage_enforcement"] == "reservation_only"
        assert client.get("/health/ready").status_code == 200
        assert (
            client.post(f"/api/v1/projects/{project}/catalog", headers=headers).status_code == 405
        )

    asyncio.run(container.close())


def test_standalone_github_workflow_mutation_endpoints_are_removed():
    with TestClient(configured_app()) as client:
        paths = client.get("/openapi.json").json()["paths"]

    assert (
        "/api/v1/projects/{project_id}/repositories/{repository_id}/workflows/{workflow_id}/dispatch"
        not in paths
    )
    assert (
        "/api/v1/projects/{project_id}/repositories/{repository_id}/workflow-runs/{run_id}/retry"
        not in paths
    )
    assert (
        "/api/v1/projects/{project_id}/repositories/{repository_id}/workflow-runs/{run_id}/cancel"
        not in paths
    )


def test_openapi_documents_unique_operations_browser_csrf_and_standard_errors():
    with TestClient(configured_app()) as client:
        schema = client.get("/openapi.json").json()

    assert {tag["name"] for tag in schema["tags"]} == {
        "identity",
        "organizations",
        "projects",
        "source control",
        "infrastructure",
        "customer Terraform infrastructure",
        "onboarding",
        "delivery",
        "environments",
        "catalog",
        "resources",
        "services",
        "health",
    }
    schemas = schema["components"]["schemas"]
    assert schemas["PreviewEnvironmentAcceptedView"]["properties"]["build_status"] == {
        "$ref": "#/components/schemas/BuildStatus"
    }
    assert schemas["BuildStatus"]["enum"] == [
        "queued",
        "running",
        "succeeded",
        "failed",
        "cancelled",
    ]
    assert "ImageBuildStatus" not in schemas
    operations = [
        operation
        for path_item in schema["paths"].values()
        for method, operation in path_item.items()
        if method in {"get", "post", "put", "patch", "delete", "options", "head", "trace"}
        and isinstance(operation, dict)
    ]
    operation_ids = [operation["operationId"] for operation in operations]
    assert len(operation_ids) == len(set(operation_ids))
    assert all(operation.get("summary") and operation.get("tags") for operation in operations)

    for path, path_item in schema["paths"].items():
        for method, operation in path_item.items():
            if not isinstance(operation, dict) or method not in {"post", "put", "patch", "delete"}:
                continue
            parameter_names = {
                parameter["name"].lower()
                for parameter in operation.get("parameters", [])
                if parameter.get("in") == "header"
            }
            protected = bool(operation.get("security"))
            if protected and path != "/api/v1/me/browser/csrf":
                assert "x-csrf-token" in parameter_names, (method, path)
            elif not protected or path == "/api/v1/me/browser/csrf":
                assert "x-csrf-token" not in parameter_names, (method, path)
            if protected or path in {"/api/v1/auth/login", "/api/v1/me/browser/csrf"}:
                assert "origin" in parameter_names, (method, path)
            assert "500" in operation["responses"], (method, path)

    create_resource = schema["paths"]["/api/v1/projects/{project_id}/resources"]["post"]
    assert any(
        parameter["name"].lower() == "idempotency-key" and parameter.get("description")
        for parameter in create_resource["parameters"]
        if parameter["in"] == "header"
    )
    assert schema["paths"]["/api/v1/projects/{project_id}/builds"]["get"]["responses"]["200"][
        "content"
    ]["application/json"]["schema"]["$ref"].endswith("BuildPage")
    assert schema["paths"]["/api/v1/projects/{project_id}/deployments"]["get"]["responses"]["200"][
        "content"
    ]["application/json"]["schema"]["$ref"].endswith("ManagedDeploymentPage")
    accepted_schema = create_resource["responses"]["202"]["content"]["application/json"]["schema"][
        "$ref"
    ]
    assert accepted_schema.endswith("AcceptedResourceOperation")
    assert "examples" in schema["components"]["schemas"]["ErrorResponse"]
    stream_response = schema["paths"][
        "/api/v1/projects/{project_id}/resource-operations/{operation_id}/events"
    ]["get"]["responses"]["200"]
    assert "examples" in stream_response["content"]["text/event-stream"]
