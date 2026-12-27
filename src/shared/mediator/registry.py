"""One immutable message-to-handler registry with execution metadata."""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

from shared.mediator.errors import RegistrationError, UnsupportedCommandOrQuery
from shared.mediator.messages import Command, Query

MessageType = type[Command[Any]] | type[Query[Any]]


@dataclass(frozen=True, slots=True)
class HandlerRegistration:
    message_type: MessageType
    handler_type: type[Any]
    external_io: bool = False


@dataclass(frozen=True, slots=True, init=False)
class HandlerRegistry:
    """Map each message type to exactly one handler registration."""

    handlers: Mapping[MessageType, HandlerRegistration]

    def __init__(self, registrations: Iterable[HandlerRegistration] = ()) -> None:
        handlers: dict[MessageType, HandlerRegistration] = {}
        for registration in registrations:
            message_type = registration.message_type
            if not isinstance(message_type, type) or not issubclass(message_type, Command | Query):
                raise RegistrationError("A handler must be registered under a command or query")
            if message_type in handlers:
                raise RegistrationError(f"{message_type.__qualname__} has more than one handler")
            if not isinstance(registration.handler_type, type):
                raise RegistrationError("A registered handler must be a class")
            handlers[message_type] = registration
        object.__setattr__(self, "handlers", MappingProxyType(handlers))

    def registration_for(self, operation: object) -> HandlerRegistration:
        if not isinstance(operation, Command | Query):
            raise UnsupportedCommandOrQuery("Unsupported command or query")
        registration = self.handlers.get(type(operation))
        if registration is None:
            raise UnsupportedCommandOrQuery("Unsupported command or query")
        return registration

    def require_messages_registered(self, messages: Iterable[MessageType]) -> None:
        for message_type in messages:
            if message_type not in self.handlers:
                raise RegistrationError(
                    "No handler for required command or query "
                    f"{message_type.__module__}.{message_type.__qualname__}"
                )
