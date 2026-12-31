"""Handler metadata, decorators, and immutable command/query registration."""

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

from backend_core.mediator.messages import Command, Query

HANDLER_METADATA = "__cqrs_handler__"
MessageType = type[Command[Any]] | type[Query[Any]]


class RegistrationError(ValueError):
    """The trusted application registration is incomplete or inconsistent."""


class UnsupportedCommandOrQuery(TypeError):
    """A caller submitted an unregistered command or query."""


@dataclass(frozen=True, slots=True)
class HandlerMetadata:
    message_type: MessageType
    external_io: bool = False


def command_handler[HandlerClassT: type](
    command_type: type[Command[Any]], *, external_io: bool = False
) -> Callable[[HandlerClassT], HandlerClassT]:
    if (
        not isinstance(command_type, type)
        or not issubclass(command_type, Command)
        or command_type is Command
    ):
        raise RegistrationError("command_handler requires a command message type")
    return _handler_decorator(command_type, external_io=external_io)


def query_handler[HandlerClassT: type](
    query_type: type[Query[Any]], *, external_io: bool = False
) -> Callable[[HandlerClassT], HandlerClassT]:
    if not isinstance(query_type, type) or not issubclass(query_type, Query) or query_type is Query:
        raise RegistrationError("query_handler requires a query message type")
    return _handler_decorator(query_type, external_io=external_io)


def _handler_decorator[HandlerClassT: type](
    message_type: MessageType, *, external_io: bool = False
) -> Callable[[HandlerClassT], HandlerClassT]:
    def decorate(handler_type: HandlerClassT) -> HandlerClassT:
        setattr(handler_type, HANDLER_METADATA, HandlerMetadata(message_type, external_io))
        return handler_type

    return decorate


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
