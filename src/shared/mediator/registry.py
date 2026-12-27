"""One immutable message-to-handler registry with execution metadata."""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Literal

from shared.mediator.errors import RegistrationError, UnsupportedCommandOrQuery
from shared.mediator.messages import Command, Query

HandlerKind = Literal["command", "query"]
MessageType = type[Command[Any]] | type[Query[Any]]


@dataclass(frozen=True, slots=True)
class HandlerRegistration:
    message_type: MessageType
    handler_type: type[Any]
    kind: HandlerKind
    external_io: bool = False


@dataclass(frozen=True, slots=True, init=False)
class HandlerRegistry:
    """Map each message type to exactly one handler and its execution category."""

    handlers: Mapping[MessageType, HandlerRegistration]
    external_io_messages: frozenset[MessageType]

    def __init__(self, registrations: Iterable[HandlerRegistration] = ()) -> None:
        handlers: dict[MessageType, HandlerRegistration] = {}
        for registration in registrations:
            message_type = registration.message_type
            if not isinstance(message_type, type) or not issubclass(message_type, Command | Query):
                raise RegistrationError("A handler must be registered under a command or query")
            if message_type in handlers:
                raise RegistrationError(f"{message_type.__qualname__} has more than one handler")
            expected_kind = "command" if issubclass(message_type, Command) else "query"
            if registration.kind != expected_kind:
                raise RegistrationError("A command or query is registered under the wrong kind")
            if not isinstance(registration.handler_type, type):
                raise RegistrationError("A registered handler must be a class")
            handlers[message_type] = registration
        object.__setattr__(self, "handlers", MappingProxyType(handlers))
        object.__setattr__(
            self,
            "external_io_messages",
            frozenset(
                registration.message_type
                for registration in handlers.values()
                if registration.external_io
            ),
        )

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
