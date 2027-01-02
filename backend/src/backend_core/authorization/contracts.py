"""Credentials and typed policy decision contracts."""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Literal
from uuid import UUID


@dataclass(frozen=True)
class SessionCredentials:
    session_token: str | None = field(repr=False)
    csrf_token: str | None = field(default=None, repr=False)
    csrf_required: bool = False
    lock_session: bool = False


@dataclass
class RequestCredentials:
    identity: SessionCredentials | None = field(default=None, repr=False)
    trusted_source: str | None = field(default=None, repr=False)
    principal_user_id: UUID | None = field(default=None, repr=False)
    principal_session_id: UUID | None = field(default=None, repr=False)


@dataclass(frozen=True, slots=True)
class AuthorizationRequest:
    subject_id: UUID
    action: str
    resource_kind: str
    subject_type: Literal["user", "system"] = "user"
    resource_id: UUID | None = None
    project_id: UUID | None = None
    role: str | None = None
    owner_id: UUID | None = None
    target_exists: bool | None = None
    repository_role: str | None = None
    requested_project_id: UUID | None = None
    organization_id: UUID | None = None
    organization_role: str | None = None
    invited_user_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class AuthorizationDecision:
    allowed: bool
    policy_revision: str | None = None
    reason: str | None = None
    visibility: Literal["all", "assigned"] | None = None


class AuthorizationDenied(Exception):
    def __init__(
        self, status: int = 403, code: str = "forbidden", message: str = "Permission denied"
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


class AuthorizationUnavailable(Exception):
    """Policy decision could not be obtained or validated."""


class AuthenticationRequired(Exception):
    """Request credentials do not identify an active principal."""


class AuthorizationDecisionPort(ABC):
    @abstractmethod
    async def evaluate(self, request: AuthorizationRequest) -> AuthorizationDecision: ...
