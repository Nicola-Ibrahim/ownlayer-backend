"""HTTP request and response models for provider workflows."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import Field

from api.core.schemas import Contract


class WorkflowView(Contract):
    id: str
    name: str
    path: str
    state: str
    html_url: str


class WorkflowPage(Contract):
    items: list[WorkflowView]
    next_cursor: str | None


class WorkflowRunView(Contract):
    id: str
    workflow_id: str
    workflow_name: str
    display_title: str | None = None
    operation_id: UUID | None = None
    build_id: UUID | None = None
    status: str
    conclusion: str | None
    event: str
    branch: str
    commit_sha: str
    web_url: str
    created_at: datetime
    updated_at: datetime


class WorkflowRunPage(Contract):
    items: list[WorkflowRunView]
    next_cursor: str | None


class WorkflowDispatchRequest(Contract):
    branch: str = Field(min_length=1, max_length=255, pattern=r"^[A-Za-z0-9._/-]+$")
    inputs: dict[str, str] = Field(default_factory=dict, max_length=20)


class WorkflowLogView(Contract):
    name: str
    content: str


class WorkflowActionAccepted(Contract):
    repository_id: UUID
    run_id: str | None = None
    status: Literal["pending"]
    status_url: str
    replayed: bool = False
