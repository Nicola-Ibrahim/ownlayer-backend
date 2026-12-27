"""Register and execute secured CQRS handlers at ACTION transaction boundaries."""

from collections.abc import Awaitable, Callable, Mapping
from typing import Any, TypeVar, cast

from dishka import AsyncContainer, Provider, Scope

from shared.application.interfaces.unit_of_work import UnitOfWork
from shared.mediator import Command, HandlerRegistry, Mediator, Query
from shared.mediator.registry import HandlerRegistration
from shared.mediator.staged import DeferredExecution, StagedHandler, StagedPersistence
from shared.result import Result

OperationT = TypeVar("OperationT", bound=Command[Any] | Query[Any])
ResponseT = TypeVar("ResponseT")
AuthorizeOperation = Callable[
    [AsyncContainer, Command[Any] | Query[Any]],
    Awaitable[Command[Any] | Query[Any]],
]
BeforeDeferredExecution = Callable[[], Awaitable[None]]


def register_handlers(
    provider: Provider,
    registry: HandlerRegistry,
) -> None:
    handlers = dict.fromkeys(
        registration.handler_type for registration in registry.handlers.values()
    )
    for handler in handlers:
        provider.provide(handler, provides=handler)


async def execute_in_action[ResponseT](
    container: AsyncContainer,
    action: Callable[[AsyncContainer], Awaitable[ResponseT]],
    context: Mapping[type[object], object] | None = None,
) -> ResponseT:
    """Run one callback in a fresh ACTION scope and its shared UnitOfWork."""
    async with container(
        scope=Scope.ACTION, context=None if context is None else dict(context)
    ) as action_container:
        unit = cast(UnitOfWork, await action_container.get(UnitOfWork))
        return await unit.run(lambda: action(action_container))


async def _dispatch_ordinary[OperationT: Command[Any] | Query[Any], ResponseT](
    container: AsyncContainer,
    registry: HandlerRegistry,
    operation: OperationT,
    *,
    registration: HandlerRegistration | None = None,
    authorize: AuthorizeOperation | None = None,
    context: Mapping[type[object], object] | None = None,
) -> ResponseT:
    """Authorize and dispatch one ordinary registered message in a single action."""
    registration = registration or registry.registration_for(operation)

    async def execute(action: AsyncContainer) -> ResponseT:
        authorized = (
            operation if authorize is None else cast(OperationT, await authorize(action, operation))
        )
        return cast(
            ResponseT,
            await Mediator(registry, action.get).execute(authorized, registration=registration),
        )

    return await execute_in_action(container, execute, context)


async def _dispatch_staged[OperationT: Command[Any] | Query[Any], ResponseT](
    container: AsyncContainer,
    registry: HandlerRegistry,
    operation: OperationT,
    *,
    registration: HandlerRegistration | None = None,
    authorize: AuthorizeOperation | None = None,
    before_deferred_execution: BeforeDeferredExecution | None = None,
    context: Mapping[type[object], object] | None = None,
) -> Result[ResponseT]:
    """Prepare transactionally, defer expensive work, then optionally persist in a new action."""
    registration = registration or registry.registration_for(operation)

    async def prepare(action: AsyncContainer) -> DeferredExecution[Any]:
        authorized = (
            operation if authorize is None else cast(OperationT, await authorize(action, operation))
        )
        handler: Any = await Mediator(registry, action.get).resolve_staged(
            authorized, registration=registration
        )
        staged_handler = cast(StagedHandler[OperationT, Any], handler)
        deferred = await staged_handler.prepare(authorized)
        if not callable(deferred):
            raise TypeError("A staged preparation must return a deferred callable")
        return deferred

    deferred = await execute_in_action(container, prepare, context)
    if before_deferred_execution is not None:
        await before_deferred_execution()
    deferred_result = await deferred()

    if not registration.persists_result:
        return Result.ok(cast(ResponseT, deferred_result))

    async def persist(action: AsyncContainer) -> Result[ResponseT]:
        authorized = (
            operation if authorize is None else cast(OperationT, await authorize(action, operation))
        )
        handler: Any = await Mediator(registry, action.get).resolve_staged(
            authorized, registration=registration
        )
        persister = cast(StagedPersistence[OperationT, Any, ResponseT], handler)
        outcome = await persister.persist(authorized, deferred_result)
        if not isinstance(outcome, Result):
            raise TypeError("A staged persistence handler must return Result")
        return outcome

    return await execute_in_action(container, persist, context)


async def dispatch_registered[OperationT: Command[Any] | Query[Any], ResponseT](
    container: AsyncContainer,
    registry: HandlerRegistry,
    operation: OperationT,
    authorize: AuthorizeOperation | None = None,
    before_deferred_execution: BeforeDeferredExecution | None = None,
    context: Mapping[type[object], object] | None = None,
) -> Result[ResponseT]:
    """Dispatch a registered ordinary or staged operation with one result convention."""
    registration = registry.registration_for(operation)
    if registration.staged:
        return await _dispatch_staged(
            container,
            registry,
            operation,
            registration=registration,
            authorize=authorize,
            before_deferred_execution=before_deferred_execution,
            context=context,
        )
    return Result.ok(
        await _dispatch_ordinary(
            container,
            registry,
            operation,
            registration=registration,
            authorize=authorize,
            context=context,
        )
    )
