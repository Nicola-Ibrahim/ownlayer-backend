"""Project-scoped workflow and deployment routes backed by GitHub Actions."""

from typing import Annotated
from uuid import UUID

from dishka.integrations.fastapi import FromDishka, inject
from fastapi import APIRouter, Header, Request, Response, status
from fastapi.responses import StreamingResponse
from fastapi.sse import EventSourceResponse
from pydantic import Field

from api.core.dependencies import Credentials
from api.core.errors import error_responses, raise_application_error
from api.core.pagination import (
    PageCursor,
    PageLimit,
    decode_cursor,
    encode_cursor,
    parse_cursor_offset,
    parse_cursor_timestamp,
)
from api.core.sse import LastEventId, progress_urls
from api.hub.delivery.deployments.schemas import (
    DeploymentAcceptedView,
    DeploymentDeletionView,
    DeploymentLogsView,
    DeploymentPage,
    DeploymentView,
    ManagedDeploymentPage,
    ManagedDeploymentView,
    PersistentDeploymentRequest,
    PreviewDeploymentRequest,
    PromoteDeploymentRequest,
)
from api.hub.delivery.progress import stream_delivery_progress
from hub.application.delivery.deployments.delete_application_deployment import (
    DeleteApplicationDeploymentCommand,
)
from hub.application.delivery.deployments.get_application_deployment import (
    GetApplicationDeploymentQuery,
)
from hub.application.delivery.deployments.get_application_deployment_logs import (
    GetApplicationDeploymentLogsQuery,
)
from hub.application.delivery.deployments.get_provider_deployment import GetProviderDeploymentQuery
from hub.application.delivery.deployments.list_application_deployments import (
    ListApplicationDeploymentsQuery,
)
from hub.application.delivery.deployments.list_provider_deployments import (
    ListProviderDeploymentsQuery,
)
from hub.application.delivery.deployments.promote_application_deployment import (
    PromoteApplicationDeploymentCommand,
)
from hub.application.delivery.deployments.request_persistent_application_deployment import (
    RequestPersistentApplicationDeploymentCommand,
)
from hub.application.delivery.deployments.request_preview_application_deployment import (
    ApplicationDeploymentAccepted,
    ApplicationDeploymentVariableInput,
    RequestPreviewApplicationDeploymentCommand,
)
from hub.contracts import HubFacade
from shared.mediator import Command

router = APIRouter()
progress_router = APIRouter()


@router.get(
    "/deployments",
    operation_id="list_deployments",
    response_model=ManagedDeploymentPage,
    responses=error_responses(401, 403, 404, 422, 503),
)
@inject
async def list_deployments(
    project_id: UUID,
    repository_id: UUID,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
    limit: PageLimit = 50,
    cursor: PageCursor = None,
) -> ManagedDeploymentPage:
    after = decode_cursor(cursor, parse_cursor_timestamp, UUID)
    query = ListApplicationDeploymentsQuery(
        project_id=project_id,
        repository_id=repository_id,
        limit=limit,
        after=(after[0], after[1]) if after else None,
    )
    result = await module.query(query)
    return result.on_match(
        lambda value: ManagedDeploymentPage(
            items=[ManagedDeploymentView.model_validate(item.model_dump()) for item in value.items],
            next_cursor=(
                encode_cursor(value.items[-1].created_at.isoformat(), str(value.items[-1].id))
                if value.has_more and value.items
                else None
            ),
        ),
        raise_application_error,
    )


@router.get(
    "/deployments/{deployment_id}",
    operation_id="get_deployment",
    response_model=ManagedDeploymentView,
    responses=error_responses(401, 403, 404, 422, 503),
)
@inject
async def get_deployment(
    project_id: UUID,
    deployment_id: UUID,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
) -> ManagedDeploymentView:
    query = GetApplicationDeploymentQuery(
        project_id=project_id,
        deployment_id=deployment_id,
    )
    result = await module.query(query)
    return result.on_match(
        lambda value: ManagedDeploymentView.model_validate(value.model_dump()),
        raise_application_error,
    )


@router.get(
    "/deployments/{deployment_id}/logs",
    operation_id="get_deployment_logs",
    response_model=DeploymentLogsView,
    responses=error_responses(401, 403, 404, 422, 503),
)
@inject
async def get_deployment_logs(
    project_id: UUID,
    deployment_id: UUID,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
) -> DeploymentLogsView:
    query = GetApplicationDeploymentLogsQuery(
        project_id=project_id,
        deployment_id=deployment_id,
    )
    result = await module.query(query)
    return result.on_match(
        lambda value: DeploymentLogsView.model_validate(value.model_dump()),
        raise_application_error,
    )


@router.delete(
    "/deployments/{deployment_id}",
    operation_id="delete_deployment",
    response_model=DeploymentDeletionView,
    status_code=status.HTTP_202_ACCEPTED,
    responses={
        **error_responses(401, 403, 404, 409, 422, 503),
        202: {"headers": {"Location": {"schema": {"type": "string"}}}},
    },
)
@inject
async def delete_deployment(
    project_id: UUID,
    deployment_id: UUID,
    request: Request,
    response: Response,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
) -> DeploymentDeletionView:
    command = DeleteApplicationDeploymentCommand(project_id=project_id, deployment_id=deployment_id)
    result = await module.execute(command)
    value = result.on_match(lambda item: item, raise_application_error)
    status_url, events_url = progress_urls(
        request,
        status_route_name="get_deployment",
        events_route_name="stream_deployment_events",
        path_parameters={"project_id": project_id, "deployment_id": deployment_id},
    )
    response.headers["Location"] = status_url
    return DeploymentDeletionView(
        **value.model_dump(), status_url=status_url, events_url=events_url
    )


@router.post(
    "/deployments",
    operation_id="request_deployment",
    response_model=DeploymentAcceptedView,
    status_code=status.HTTP_202_ACCEPTED,
    responses={
        **error_responses(401, 403, 404, 409, 422, 503),
        202: {"headers": {"Location": {"schema": {"type": "string"}}}},
    },
)
@inject
async def request_deployment(
    project_id: UUID,
    request: Annotated[
        PreviewDeploymentRequest | PersistentDeploymentRequest,
        Field(discriminator="kind"),
    ],
    http_request: Request,
    response: Response,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
    idempotency_key: Annotated[
        str,
        Header(
            alias="Idempotency-Key",
            min_length=1,
            max_length=128,
            pattern=r"^[A-Za-z0-9._:-]+$",
            description="Stable client-generated key reused when retrying the same request.",
        ),
    ],
) -> DeploymentAcceptedView:
    command: Command[ApplicationDeploymentAccepted]
    if isinstance(request, PreviewDeploymentRequest):
        command = RequestPreviewApplicationDeploymentCommand(
            project_id=project_id,
            build_id=request.build_id,
            environment_id=request.environment_id,
            idempotency_key=idempotency_key,
            target_id=request.target_id,
            service_name=request.service_name,
            port=request.port,
            health_check_path=request.health_check_path,
            health_check_timeout_seconds=request.health_check_timeout_seconds,
            cpu_millis=request.cpu_millis,
            memory_bytes=request.memory_bytes,
            environment=tuple(
                ApplicationDeploymentVariableInput(**item.model_dump())
                for item in request.environment
            ),
        )
    else:
        command = RequestPersistentApplicationDeploymentCommand(
            project_id=project_id,
            build_id=request.build_id,
            environment_id=request.environment_id,
            idempotency_key=idempotency_key,
        )
    result = await module.execute(command)
    value = result.on_match(lambda item: item, raise_application_error)
    status_url, events_url = progress_urls(
        http_request,
        status_route_name="get_deployment",
        events_route_name="stream_deployment_events",
        path_parameters={"project_id": project_id, "deployment_id": value.deployment_id},
    )
    response.headers["Location"] = status_url
    return DeploymentAcceptedView(
        **value.model_dump(), status_url=status_url, events_url=events_url
    )


@router.post(
    "/deployments/{deployment_id}/promote",
    operation_id="promote_deployment",
    response_model=DeploymentAcceptedView,
    status_code=status.HTTP_202_ACCEPTED,
    responses={
        **error_responses(401, 403, 404, 409, 422, 503),
        202: {"headers": {"Location": {"schema": {"type": "string"}}}},
    },
)
@inject
async def promote_deployment(
    project_id: UUID,
    deployment_id: UUID,
    request: PromoteDeploymentRequest,
    http_request: Request,
    response: Response,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
    idempotency_key: Annotated[
        str,
        Header(
            alias="Idempotency-Key",
            min_length=1,
            max_length=128,
            pattern=r"^[A-Za-z0-9._:-]+$",
            description="Stable client-generated key reused when retrying the same request.",
        ),
    ],
) -> DeploymentAcceptedView:
    command = PromoteApplicationDeploymentCommand(
        project_id=project_id,
        deployment_id=deployment_id,
        production_environment_id=request.production_environment_id,
        idempotency_key=idempotency_key,
    )
    result = await module.execute(command)
    value = result.on_match(lambda item: item, raise_application_error)
    status_url, events_url = progress_urls(
        http_request,
        status_route_name="get_deployment",
        events_route_name="stream_deployment_events",
        path_parameters={"project_id": project_id, "deployment_id": value.deployment_id},
    )
    response.headers["Location"] = status_url
    return DeploymentAcceptedView(
        **value.model_dump(), status_url=status_url, events_url=events_url
    )


@router.get(
    "/repositories/{repository_id}/provider-deployments",
    operation_id="list_provider_deployments",
    response_model=DeploymentPage,
    responses=error_responses(400, 401, 403, 404, 422, 503),
)
@inject
async def list_provider_deployments(
    project_id: UUID,
    repository_id: UUID,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
    limit: PageLimit = 50,
    cursor: PageCursor = None,
) -> DeploymentPage:
    after = decode_cursor(cursor, parse_cursor_offset)
    query = ListProviderDeploymentsQuery(
        project_id=project_id,
        repository_id=repository_id,
        offset=after[0] if after else 0,
        limit=limit,
    )
    result = await module.query(query)
    return result.on_match(
        lambda result: DeploymentPage(
            items=[DeploymentView.model_validate(value.model_dump()) for value in result.items],
            next_cursor=(
                encode_cursor(str(query.offset + len(result.items))) if result.has_more else None
            ),
        ),
        raise_application_error,
    )


@router.get(
    "/repositories/{repository_id}/provider-deployments/{deployment_id}",
    operation_id="get_provider_deployment",
    response_model=DeploymentView,
    responses=error_responses(401, 403, 404, 503),
)
@inject
async def get_provider_deployment(
    project_id: UUID,
    repository_id: UUID,
    deployment_id: str,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
) -> DeploymentView:
    query = GetProviderDeploymentQuery(
        project_id=project_id,
        repository_id=repository_id,
        deployment_id=deployment_id,
    )
    result = await module.query(query)
    return result.on_match(
        lambda value: DeploymentView.model_validate(value.model_dump()), raise_application_error
    )


@progress_router.get(
    "/deployments/{deployment_id}/events",
    operation_id="stream_deployment_events",
    response_class=StreamingResponse,
    response_model=None,
    responses={
        200: {
            "description": "Server-sent managed deployment status snapshots",
            "content": {"text/event-stream": {"schema": {"type": "string"}}},
        },
        **error_responses(401, 403, 404, 422, 503),
    },
    summary="Stream managed deployment progress",
    description=(
        "Streams committed snapshots from the project and repository scoped Get query. "
        "Access is rechecked on every poll; reconnects may skip intermediate states."
    ),
)
@inject
async def stream_deployment_events(
    project_id: UUID,
    deployment_id: UUID,
    request: Request,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
    last_event_id: LastEventId = None,
) -> EventSourceResponse:
    query = GetApplicationDeploymentQuery(
        project_id=project_id,
        deployment_id=deployment_id,
    )

    async def fetch_snapshot() -> ManagedDeploymentView:
        result = await module.query(query)
        value = result.on_match(lambda item: item, raise_application_error)
        return ManagedDeploymentView.model_validate(value.model_dump())

    return await stream_delivery_progress(
        request=request,
        fetch_snapshot=fetch_snapshot,
        terminal_statuses=frozenset({"ready", "failed", "cancelled", "deleted"}),
        last_event_id=last_event_id,
        resource_name="deployment",
    )
