"""Public CQRS message, registration, and execution types."""

from backend_core.mediator.discovery import HandlerDiscovery
from backend_core.mediator.mediator import Mediator
from backend_core.mediator.messages import AuthorizationMetadata, Command, Query
from backend_core.mediator.registry import (
    HandlerRegistration,
    HandlerRegistry,
    RegistrationError,
    UnsupportedCommandOrQuery,
    command_handler,
    query_handler,
)

__all__ = [
    "Command",
    "AuthorizationMetadata",
    "HandlerDiscovery",
    "HandlerRegistration",
    "HandlerRegistry",
    "Mediator",
    "Query",
    "RegistrationError",
    "UnsupportedCommandOrQuery",
    "command_handler",
    "query_handler",
]
