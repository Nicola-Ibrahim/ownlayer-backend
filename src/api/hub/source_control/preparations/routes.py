"""Project-scoped GitHub connector, repository, and access routes."""

from typing import Annotated
from uuid import UUID

from dishka.integrations.fastapi import FromDishka, inject
from fastapi import APIRouter, Query, Request, Response, status
from fastapi.responses import StreamingResponse
from fastapi.sse import EventSourceResponse
from pydantic import SecretBytes

from api.core.dependencies import Credentials
from api.core.errors import application_error, error_responses, raise_application_error
from api.core.sse import LastEventId, progress_urls, stream_progress_snapshots
from api.hub.source_control.preparations.schemas import (
    SourcePreparationAcceptedView,
    SourcePreparationRequest,
    SourcePreparationView,
)
from hub.application.interfaces.source_control import MAX_SOURCE_ARCHIVE_BYTES
from hub.application.shared.errors import HubApplicationError
from hub.application.source_control.source.get_source_preparation import GetSourcePreparationQuery
from hub.application.source_control.source.publish_source_import import (
    GetSourceImportQuery,
    PublishSourceImportCommand,
    PublishSourceImportResult,
)
from hub.application.source_control.source.request_source_preparation import (
    RequestSourcePreparationCommand,
)
from hub.application.source_control.source.review_source_import import (
    ReviewSourceImportQuery,
    SourceImportReviewResult,
)
from hub.contracts import HubFacade

router = APIRouter(prefix="/projects/{project_id}")


@router.post(
    "/source-preparations",
    operation_id="request_source_preparation",
    response_model=SourcePreparationAcceptedView,
    status_code=status.HTTP_202_ACCEPTED,
    responses={
        **error_responses(401, 403, 404, 409, 422, 503),
        202: {"headers": {"Location": {"schema": {"type": "string"}}}},
    },
)
@inject
async def request_source_preparation(
    project_id: UUID,
    body: SourcePreparationRequest,
    request: Request,
    response: Response,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
) -> SourcePreparationAcceptedView:
    command = RequestSourcePreparationCommand(
        project_id=project_id,
        repository_id=body.repository_id,
        ref=body.ref,
        application_module=body.application_module,
        dependency_manifest_path=body.dependency_manifest_path,
    )
    result = await module.execute(command)
    preparation = result.on_match(
        lambda value: SourcePreparationView.model_validate(value.model_dump()),
        raise_application_error,
    )
    status_url, events_url = progress_urls(
        request,
        status_route_name="get_source_preparation",
        events_route_name="stream_source_preparation_events",
        path_parameters={
            "project_id": project_id,
            "preparation_id": preparation.preparation_id,
        },
    )
    response.headers["Location"] = status_url
    return SourcePreparationAcceptedView(
        **preparation.model_dump(), status_url=status_url, events_url=events_url
    )


@router.get(
    "/source-preparations/{preparation_id}",
    operation_id="get_source_preparation",
    response_model=SourcePreparationView,
    responses=error_responses(401, 403, 404, 503),
)
@inject
async def get_source_preparation(
    project_id: UUID,
    preparation_id: UUID,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
) -> SourcePreparationView:
    query = GetSourcePreparationQuery(
        project_id=project_id,
        preparation_id=preparation_id,
    )
    result = await module.query(query)
    return result.on_match(
        lambda value: SourcePreparationView.model_validate(value.model_dump()),
        raise_application_error,
    )


@router.get(
    "/source-preparations/{preparation_id}/events",
    operation_id="stream_source_preparation_events",
    response_class=StreamingResponse,
    response_model=None,
    responses={
        200: {
            "description": "Current source preparation status snapshots",
            "content": {"text/event-stream": {"schema": {"type": "string"}}},
        },
        **error_responses(401, 403, 404, 422, 503),
    },
)
@inject
async def stream_source_preparation_events(
    project_id: UUID,
    preparation_id: UUID,
    request: Request,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
    last_event_id: LastEventId = None,
) -> EventSourceResponse:
    query = GetSourcePreparationQuery(project_id=project_id, preparation_id=preparation_id)

    async def fetch_snapshot() -> SourcePreparationView:
        result = await module.query(query)
        value = result.on_match(lambda item: item, raise_application_error)
        return SourcePreparationView.model_validate(value.model_dump())

    return await stream_progress_snapshots(
        request=request,
        fetch_snapshot=fetch_snapshot,
        terminal_statuses=frozenset({"succeeded", "failed", "cancelled"}),
        last_event_id=last_event_id,
        resource_name="source_preparation",
    )


@router.post(
    "/connectors/{connector_id}/source-import/review",
    response_model=SourceImportReviewResult,
    responses=error_responses(401, 403, 404, 413, 422, 503),
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {"application/zip": {"schema": {"type": "string", "format": "binary"}}},
        }
    },
)
@inject
async def review_source_import(
    project_id: UUID,
    connector_id: UUID,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
    request: Request,
) -> SourceImportReviewResult:
    archive = bytearray()
    async for chunk in request.stream():
        if len(archive) + len(chunk) > MAX_SOURCE_ARCHIVE_BYTES:
            raise application_error(
                HubApplicationError(
                    "source_archive_too_large",
                    "Source archive exceeds the upload size limit",
                    kind="response_too_large",
                )
            )
        archive.extend(chunk)
    query = ReviewSourceImportQuery(
        project_id=project_id,
        connector_id=connector_id,
        archive=SecretBytes(bytes(archive)),
    )
    result = await module.query(query)
    return result.on_match(lambda value: value, raise_application_error)


@router.post(
    "/connectors/{connector_id}/source-import/publish",
    response_model=PublishSourceImportResult,
    status_code=status.HTTP_202_ACCEPTED,
    responses={
        **error_responses(401, 403, 404, 409, 413, 422, 502, 503),
        202: {"headers": {"Location": {"schema": {"type": "string"}}}},
    },
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {"application/zip": {"schema": {"type": "string", "format": "binary"}}},
        }
    },
)
@inject
async def publish_source_import(
    project_id: UUID,
    connector_id: UUID,
    request: Request,
    response: Response,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
    archive_sha256: Annotated[str, Query(pattern=r"^[0-9a-f]{64}$")],
    repository_name: Annotated[
        str, Query(min_length=1, max_length=100, pattern=r"^[A-Za-z0-9_.-]+$")
    ],
    description: Annotated[str | None, Query(max_length=200)] = None,
    exclude_path: Annotated[tuple[str, ...], Query()] = (),
    approve_warning_path: Annotated[tuple[str, ...], Query()] = (),
) -> PublishSourceImportResult:
    archive = bytearray()
    async for chunk in request.stream():
        if len(archive) + len(chunk) > MAX_SOURCE_ARCHIVE_BYTES:
            raise application_error(
                HubApplicationError(
                    "source_archive_too_large",
                    "Source archive exceeds the upload size limit",
                    kind="response_too_large",
                )
            )
        archive.extend(chunk)
    command = PublishSourceImportCommand(
        project_id=project_id,
        connector_id=connector_id,
        archive_sha256=archive_sha256,
        repository_name=repository_name,
        description=description,
        exclude_paths=exclude_path,
        approved_warning_paths=approve_warning_path,
        archive=SecretBytes(bytes(archive)),
    )
    result = await module.execute(command)
    accepted = result.on_match(lambda value: value, raise_application_error)
    response.headers["Location"] = str(
        request.url_for(
            "get_source_import",
            project_id=str(project_id),
            import_id=str(accepted.import_id),
        )
    )
    return accepted


@router.get(
    "/source-imports/{import_id}",
    operation_id="get_source_import",
    response_model=PublishSourceImportResult,
    responses=error_responses(401, 403, 404, 503),
)
@inject
async def get_source_import(
    project_id: UUID,
    import_id: UUID,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
) -> PublishSourceImportResult:
    result = await module.query(GetSourceImportQuery(project_id=project_id, import_id=import_id))
    return result.on_match(lambda value: value, raise_application_error)
