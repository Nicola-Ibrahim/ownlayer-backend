"""Typed commands and queries dispatched by the shared mediator."""

from dataclasses import dataclass
from typing import ClassVar, Literal

AuthorizationMode = Literal["protected", "public", "internal"]


@dataclass(frozen=True, slots=True)
class AuthorizationMetadata:
    """Explicit policy identity attached to each CQRS message type."""

    action: str | None = None
    resource: str | None = None
    mode: AuthorizationMode = "protected"


class Command[ResultT]:
    """A state-changing request with a statically known result type."""

    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata()


class Query[ResultT]:
    """A read request with a statically known result type."""

    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata()
