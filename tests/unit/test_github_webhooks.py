import hashlib
import hmac
from uuid import UUID

from dishka import Provider, Scope, make_async_container, provide
from dishka.integrations.fastapi import FastapiProvider
from fastapi.testclient import TestClient

from api.app import create_app
from backend_core.result import Result
from backend_settings import BackendSettings
from hub.application.environments.process_pull_request_closed import (
    ProcessPullRequestClosedCommand,
)
from hub.contracts import GitHubWebhookProcessor, HubFacade

_DELIVERY_ID = UUID("d5bcbce8-470c-4c95-8c67-31b7a09c91ae")


class FakeWebhookProcessor(GitHubWebhookProcessor):
    def __init__(self) -> None:
        self.commands: list[ProcessPullRequestClosedCommand] = []

    async def process_closed_pull_request(
        self,
        *,
        provider_repository_id: str,
        pull_request_number: int,
        delivery_id: UUID,
    ) -> Result[None]:
        command = ProcessPullRequestClosedCommand(
            provider_repository_id=provider_repository_id,
            pull_request_number=pull_request_number,
            delivery_id=delivery_id,
        )
        self.commands.append(command)
        return Result.ok(None)


class WebhookProvider(Provider):
    def __init__(self, secret: str, facade: FakeWebhookProcessor) -> None:
        super().__init__()
        self._settings = BackendSettings(
            token_pepper="webhook-test-token-pepper-1234567890",
            github_webhook_secret=secret,
        )
        self._facade = facade

    @provide(scope=Scope.APP)
    def settings(self) -> BackendSettings:
        return self._settings

    @provide(scope=Scope.REQUEST)
    def github_webhook_processor(self) -> GitHubWebhookProcessor:
        return self._facade


def _client(secret: str) -> tuple[TestClient, FakeWebhookProcessor]:
    facade = FakeWebhookProcessor()
    container = make_async_container(WebhookProvider(secret, facade), FastapiProvider())
    return TestClient(create_app(container=container)), facade


def _signature(secret: str, body: bytes) -> str:
    digest = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def test_user_facade_contract_does_not_expose_generic_internal_execution():
    assert not hasattr(HubFacade, "execute_internal")
    assert hasattr(GitHubWebhookProcessor, "process_closed_pull_request")
    assert not hasattr(GitHubWebhookProcessor, "execute_internal")


def test_github_webhook_requires_valid_signature():
    secret = "webhook-secret-with-sufficient-length-123"
    body = b'{"action":"closed"}'
    client, facade = _client(secret)
    with client:
        response = client.post(
            "/api/v1/webhooks/github",
            content=body,
            headers={
                "X-GitHub-Event": "pull_request",
                "X-Hub-Signature-256": "sha256=" + "0" * 64,
                "X-GitHub-Delivery": str(_DELIVERY_ID),
            },
        )
    assert response.status_code == 401
    assert facade.commands == []


def test_closed_pull_request_webhook_dispatches_deduplicated_internal_command():
    secret = "webhook-secret-with-sufficient-length-123"
    body = (
        b'{"action":"closed","repository":{"id":3456},'
        b'"pull_request":{"number":27,"state":"closed"}}'
    )
    client, facade = _client(secret)
    with client:
        response = client.post(
            "/api/v1/webhooks/github",
            content=body,
            headers={
                "X-GitHub-Event": "pull_request",
                "X-Hub-Signature-256": _signature(secret, body),
                "X-GitHub-Delivery": str(_DELIVERY_ID),
            },
        )
    assert response.status_code == 202
    assert response.json() == {"queued": True}
    assert facade.commands == [
        ProcessPullRequestClosedCommand(
            provider_repository_id="3456",
            pull_request_number=27,
            delivery_id=_DELIVERY_ID,
        )
    ]


def test_unrelated_github_events_are_acknowledged_without_dispatch():
    secret = "webhook-secret-with-sufficient-length-123"
    body = b'{"action":"created"}'
    client, facade = _client(secret)
    with client:
        response = client.post(
            "/api/v1/webhooks/github",
            content=body,
            headers={
                "X-GitHub-Event": "issues",
                "X-Hub-Signature-256": _signature(secret, body),
            },
        )
    assert response.status_code == 202
    assert response.json() == {"queued": False}
    assert facade.commands == []
