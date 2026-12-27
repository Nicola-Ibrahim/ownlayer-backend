"""Mediator registration and execute-only resolution contracts."""

import asyncio

import pytest

from shared.mediator import (
    Command,
    HandlerRegistration,
    HandlerRegistry,
    Mediator,
    Query,
    RegistrationError,
    UnsupportedCommandOrQuery,
)


class ChangeNameCommand(Command[str]):
    pass


class ReadNameQuery(Query[str]):
    pass


class ChangeNameHandler:
    async def execute(self, command_or_query: ChangeNameCommand) -> str:
        return "changed"


class ReadNameHandler:
    async def execute(self, command_or_query: ReadNameQuery) -> str:
        return "read"


class ExternalNameQuery(Query[str]):
    pass


class ExternalNameHandler:
    async def execute(self, query: ExternalNameQuery) -> str:
        return "external-read"


def test_registry_rejects_duplicates_and_wrong_message_kinds() -> None:
    with pytest.raises(RegistrationError, match="more than one"):
        HandlerRegistry([HandlerRegistration(ChangeNameCommand, ChangeNameHandler, "command")] * 2)
    with pytest.raises(RegistrationError, match="wrong kind"):
        HandlerRegistry([HandlerRegistration(ReadNameQuery, ReadNameHandler, "command")])


def test_mediator_resolves_only_selected_handler_and_rejects_unknown() -> None:
    selected: list[type[object]] = []
    registry = HandlerRegistry(
        [
            HandlerRegistration(ChangeNameCommand, ChangeNameHandler, "command"),
            HandlerRegistration(ReadNameQuery, ReadNameHandler, "query"),
        ]
    )

    async def resolve(handler: type[object]) -> object:
        selected.append(handler)
        return handler()

    module = Mediator(registry, resolve)

    async def run() -> None:
        assert await module.execute(ChangeNameCommand()) == "changed"
        assert selected == [ChangeNameHandler]
        assert await module.execute(ReadNameQuery()) == "read"
        assert selected == [ChangeNameHandler, ReadNameHandler]
        with pytest.raises(UnsupportedCommandOrQuery, match="Unsupported command or query"):
            await Mediator(HandlerRegistry(), resolve).execute(ChangeNameCommand())

    asyncio.run(run())


def test_registry_exposes_only_external_io_execution_metadata() -> None:
    registry = HandlerRegistry(
        [
            HandlerRegistration(ChangeNameCommand, ChangeNameHandler, "command"),
            HandlerRegistration(
                ExternalNameQuery,
                ExternalNameHandler,
                "query",
                external_io=True,
            ),
        ]
    )
    assert registry.external_io_messages == frozenset({ExternalNameQuery})
