"""Project-scoped GitHub connector, repository, and access routes."""

from typing import Annotated
from uuid import UUID

from dishka.integrations.fastapi import FromDishka, inject
from fastapi import APIRouter, Query, Request, status
from pydantic import SecretBytes

from api.core.dependencies import ProjectCredentials
from api.core.errors import application_error, error_responses, raise_application_error
from api.hub.source_control.schemas import (
    SourcePreparationRequest,
    SourcePreparationView,
)
from hub.application.interfaces.source_control import MAX_SOURCE_ARCHIVE_BYTES
from hub.application.shared.errors import HubApplicationError
from hub.application.source_control.source.import_source import (
    PublishSourceImportCommand,
    PublishSourceImportResult,
)
from hub.application.source_control.source.preparation import (
    GetSourcePreparationQuery,
    RequestSourcePreparationCommand,
)
from hub.application.source_control.source.review_import import (
    ReviewSourceImportQuery,
    SourceImportReviewResult,
)
from hub.contracts import HubFacade

router = APIRouter()


@router.post(
    "/projects/{project_id}/source-preparations",
    operation_id="request_source_preparation",
    response_model=SourcePreparationView,
    status_code=status.HTTP_202_ACCEPTED,
    responses=error_responses(401, 403, 404, 409, 422, 503),
)
@inject
async def request_source_preparation(
    project_id: UUID,
    body: SourcePreparationRequest,
    _credentials: ProjectCredentials,
    module: FromDishka[HubFacade],
) -> SourcePreparationView:
    command = RequestSourcePreparationCommand(
        project_id=project_id,
        repository_id=body.repository_id,
        ref=body.ref,
        application_module=body.application_module,
        dependency_manifest_path=body.dependency_manifest_path,
    )
    result = await module.execute(command)
    return result.on_match(
        lambda value: SourcePreparationView.model_validate(value.model_dump()),
        raise_application_error,
    )


@router.get(
    "/projects/{project_id}/source-preparations/{preparation_id}",
    operation_id="get_source_preparation",
    response_model=SourcePreparationView,
    responses=error_responses(401, 403, 404, 503),
)
@inject
async def get_source_preparation(
    project_id: UUID,
    preparation_id: UUID,
    _credentials: ProjectCredentials,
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


@router.post(
    "/projects/{project_id}/connectors/{connector_id}/source-import/review",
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
    _credentials: ProjectCredentials,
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
    "/projects/{project_id}/connectors/{connector_id}/source-import/publish",
    response_model=PublishSourceImportResult,
    status_code=status.HTTP_201_CREATED,
    responses=error_responses(401, 403, 404, 409, 413, 422, 502, 503),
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
    _credentials: ProjectCredentials,
    module: FromDishka[HubFacade],
    import_id: Annotated[UUID, Query()],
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
        import_id=import_id,
        archive_sha256=archive_sha256,
        repository_name=repository_name,
        description=description,
        exclude_paths=exclude_path,
        approved_warning_paths=approve_warning_path,
        archive=SecretBytes(bytes(archive)),
    )
    result = await module.execute(command)
    return result.on_match(lambda value: value, raise_application_error)
