"""Public CQRS message, registration, and execution types."""

from shared.mediator.discovery import HandlerDiscovery
from shared.mediator.mediator import Mediator
from shared.mediator.messages import AuthorizationMetadata, Command, Query
from shared.mediator.registry import (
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
