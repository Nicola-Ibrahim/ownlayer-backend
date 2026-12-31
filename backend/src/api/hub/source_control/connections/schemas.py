"""HTTP models for provider connections."""

from datetime import datetime
from uuid import UUID

from api.core.schemas import Contract


class SourceControlConnectionView(Contract):
    id: UUID
    project_id: UUID
    provider: str
    account: str
    connected_by: UUID
    connected_at: datetime
    connected: bool


class SourceControlConnectionPage(Contract):
    items: list[SourceControlConnectionView]
    next_cursor: str | None
