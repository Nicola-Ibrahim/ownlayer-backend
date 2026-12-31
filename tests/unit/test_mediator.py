"""Mediator registration and execute-only resolution contracts."""

import asyncio

import pytest

from backend_core.mediator import (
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


def test_registry_rejects_duplicates_and_non_message_types() -> None:
    with pytest.raises(RegistrationError, match="more than one"):
        HandlerRegistry([HandlerRegistration(ChangeNameCommand, ChangeNameHandler)] * 2)
    with pytest.raises(RegistrationError, match="command or query"):
        HandlerRegistry([HandlerRegistration(str, ReadNameHandler)])  # type: ignore[arg-type]


def test_mediator_resolves_only_selected_handler_and_rejects_unknown() -> None:
    selected: list[type[object]] = []
    registry = HandlerRegistry(
        [
            HandlerRegistration(ChangeNameCommand, ChangeNameHandler),
            HandlerRegistration(ReadNameQuery, ReadNameHandler),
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


def test_registry_keeps_external_io_metadata_on_its_registration() -> None:
    registry = HandlerRegistry(
        [
            HandlerRegistration(ChangeNameCommand, ChangeNameHandler),
            HandlerRegistration(
                ExternalNameQuery,
                ExternalNameHandler,
                external_io=True,
            ),
        ]
    )
    assert registry.handlers[ExternalNameQuery].external_io
