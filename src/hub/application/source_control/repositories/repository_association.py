"""Apply local repository association rules against freshly loaded state."""

from hub.application.interfaces.source_control import (
    ConnectedRepositoryRepository,
    SourceControlConnectionRepository,
)
from hub.application.shared.errors import HubApplicationError
from hub.domain.errors import DomainError
from hub.domain.source_control.repository import ConnectedRepository


async def associate_repository(
    connections: SourceControlConnectionRepository,
    repositories: ConnectedRepositoryRepository,
    candidate: ConnectedRepository,
    *,
    allow_existing: bool,
    conflict_message: str,
) -> ConnectedRepository:
    """Revalidate connector ownership and atomically associate the candidate."""
    connection = await connections.get_source_control_connection(
        project_id=candidate.project_id,
        connector_id=candidate.connection_id,
        for_update=True,
    )
    if connection is None:
        raise HubApplicationError(
            "connector_not_found", "GitHub connector was not found", kind="not_found"
        )
    if not connection.connected:
        raise HubApplicationError(
            "connector_disconnected",
            "The GitHub connector was disconnected before repository association",
            kind="unavailable",
        )
    try:
        associated = connection.connect_repository(
            repository_id=candidate.id,
            provider_repository_id=candidate.provider_repository_id,
            slug=candidate.slug.value,
            web_url=candidate.web_url,
            default_branch=candidate.default_branch,
        )
    except DomainError as error:
        raise HubApplicationError(
            "connector_disconnected",
            "The GitHub connector was disconnected before repository association",
            kind="unavailable",
        ) from error

    existing = await repositories.get_repository_by_provider_id(
        project_id=candidate.project_id,
        connector_id=candidate.connection_id,
        provider_repository_id=candidate.provider_repository_id,
    )
    if existing is not None:
        if existing.connected:
            if allow_existing:
                return existing
            raise HubApplicationError(
                "repository_already_connected", conflict_message, kind="conflict"
            )
        associated = existing.reconnect(associated)
    if await repositories.connect_repository(associated):
        return associated
    raced = await repositories.get_repository_by_provider_id(
        project_id=candidate.project_id,
        connector_id=candidate.connection_id,
        provider_repository_id=candidate.provider_repository_id,
    )
    if allow_existing and raced is not None and raced.connected:
        return raced
    raise HubApplicationError("repository_already_connected", conflict_message, kind="conflict")
