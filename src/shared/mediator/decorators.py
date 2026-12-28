"""Metadata-only CQRS handler decorators."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, TypeVar

from shared.mediator.errors import RegistrationError
from shared.mediator.messages import Command, Query

HandlerClassT = TypeVar("HandlerClassT", bound=type)
HANDLER_METADATA = "__cqrs_handler__"


@dataclass(frozen=True, slots=True)
class HandlerMetadata:
    message_type: type[Command[Any]] | type[Query[Any]]
    external_io: bool = False


def command_handler(
    command_type: type[Command[Any]],
    *,
    external_io: bool = False,
) -> Callable[[HandlerClassT], HandlerClassT]:
    if (
        not isinstance(command_type, type)
        or not issubclass(command_type, Command)
        or command_type is Command
    ):
        raise RegistrationError("command_handler requires a command message type")
    return _handler_decorator(command_type, external_io=external_io)


def query_handler(
    query_type: type[Query[Any]],
    *,
    external_io: bool = False,
) -> Callable[[HandlerClassT], HandlerClassT]:
    if not isinstance(query_type, type) or not issubclass(query_type, Query) or query_type is Query:
        raise RegistrationError("query_handler requires a query message type")
    return _handler_decorator(query_type, external_io=external_io)


def _handler_decorator(
    message_type: type[Command[Any]] | type[Query[Any]],
    *,
    external_io: bool = False,
) -> Callable[[HandlerClassT], HandlerClassT]:
    def decorate(handler_type: HandlerClassT) -> HandlerClassT:
        setattr(
            handler_type,
            HANDLER_METADATA,
            HandlerMetadata(message_type, external_io),
        )
        return handler_type

    return decorate
