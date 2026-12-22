"""Authenticated inbound GitHub webhook endpoints."""

import hashlib
import hmac
from typing import Annotated
from uuid import UUID

from dishka.integrations.fastapi import FromDishka, inject
from fastapi import APIRouter, Header, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from api.core.errors import raise_application_error
from backend_settings import BackendSettings
from hub.contracts import GitHubWebhookProcessor

_MAX_WEBHOOK_BODY_BYTES = 1_048_576
router = APIRouter(tags=["source control"])


class GitHubWebhookPullRequest(BaseModel):
    model_config = ConfigDict(strict=True, extra="ignore")

    number: int = Field(gt=0)


class GitHubWebhookRepository(BaseModel):
    model_config = ConfigDict(strict=True, extra="ignore")

    id: int = Field(gt=0)


class GitHubPullRequestWebhook(BaseModel):
    model_config = ConfigDict(strict=True, extra="ignore")

    action: str
    repository: GitHubWebhookRepository
    pull_request: GitHubWebhookPullRequest


def valid_signature(*, body: bytes, signature: str | None, secret: str) -> bool:
    if not isinstance(signature, str) or not signature.startswith("sha256="):
        return False
    expected = "sha256=" + hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature)


async def _read_webhook_body(request: Request) -> bytes:
    content_length = request.headers.get("content-length")
    if content_length is not None:
        try:
            if int(content_length) > _MAX_WEBHOOK_BODY_BYTES:
                raise HTTPException(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE)
        except ValueError:
            raise HTTPException(status.HTTP_400_BAD_REQUEST) from None

    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > _MAX_WEBHOOK_BODY_BYTES:
            raise HTTPException(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE)
        chunks.append(chunk)
    return b"".join(chunks)


@router.post("/webhooks/github", status_code=status.HTTP_202_ACCEPTED)
@inject
async def receive_github_webhook(
    request: Request,
    settings: FromDishka[BackendSettings],
    processor: FromDishka[GitHubWebhookProcessor],
    x_github_event: Annotated[str | None, Header(alias="X-GitHub-Event")] = None,
    x_hub_signature_256: Annotated[str | None, Header(alias="X-Hub-Signature-256")] = None,
    x_github_delivery: Annotated[str | None, Header(alias="X-GitHub-Delivery")] = None,
) -> dict[str, bool]:
    secret = settings.github_webhook_secret
    if secret is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE)

    body = await _read_webhook_body(request)
    if not valid_signature(
        body=body,
        signature=x_hub_signature_256,
        secret=secret.get_secret_value(),
    ):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED)
    if x_github_event != "pull_request":
        return {"queued": False}

    try:
        webhook = GitHubPullRequestWebhook.model_validate_json(body)
    except ValidationError:
        raise HTTPException(status.HTTP_400_BAD_REQUEST) from None
    if webhook.action != "closed":
        return {"queued": False}

    try:
        delivery_id = UUID(x_github_delivery) if x_github_delivery is not None else None
    except ValueError:
        raise HTTPException(status.HTTP_400_BAD_REQUEST) from None
    if delivery_id is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST)

    result = await processor.process_closed_pull_request(
        provider_repository_id=str(webhook.repository.id),
        pull_request_number=webhook.pull_request.number,
        delivery_id=delivery_id,
    )
    return result.on_match(lambda _: {"queued": True}, raise_application_error)
