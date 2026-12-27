"""Metadata-only CQRS handler decorators."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal, TypeVar

from shared.mediator.messages import Command, Query

HandlerClassT = TypeVar("HandlerClassT", bound=type)
HandlerKind = Literal["command", "query"]
HANDLER_METADATA = "__cqrs_handler__"


@dataclass(frozen=True, slots=True)
class HandlerMetadata:
    kind: HandlerKind
    message_type: type[Command[Any]] | type[Query[Any]]
    staged: bool = False
    persists_result: bool = False


def command_handler(
    command_type: type[Command[Any]],
    *,
    staged: bool = False,
    persists_result: bool = False,
) -> Callable[[HandlerClassT], HandlerClassT]:
    return _handler_decorator(
        "command",
        command_type,
        staged=staged,
        persists_result=persists_result,
    )


def query_handler(
    query_type: type[Query[Any]],
    *,
    staged: bool = False,
    persists_result: bool = False,
) -> Callable[[HandlerClassT], HandlerClassT]:
    return _handler_decorator("query", query_type, staged=staged, persists_result=persists_result)


def _handler_decorator(
    kind: HandlerKind,
    message_type: type[Command[Any]] | type[Query[Any]],
    *,
    staged: bool = False,
    persists_result: bool = False,
) -> Callable[[HandlerClassT], HandlerClassT]:
    def decorate(handler_type: HandlerClassT) -> HandlerClassT:
        setattr(
            handler_type,
            HANDLER_METADATA,
            HandlerMetadata(kind, message_type, staged, persists_result),
        )
        return handler_type

    return decorate
