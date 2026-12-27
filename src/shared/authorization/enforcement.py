"""Shared authorization enforcement for application facades."""

from collections.abc import Callable
from dataclasses import replace
from uuid import UUID

from shared.authorization.interfaces import AuthorizationDecisionPort, AuthorizationUnavailable
from shared.authorization.models import AuthorizationDecision, AuthorizationRequest
from shared.mediator.messages import Command, Query


def authorization_action_for(command_or_query: object) -> str:
    if isinstance(command_or_query, str) and command_or_query:
        return command_or_query
    if isinstance(command_or_query, type):
        if not issubclass(command_or_query, Command | Query):
            raise ValueError(
                f"No stable authorization action is configured for {command_or_query.__qualname__}"
            )
        authorization = command_or_query.authorization
        request_type = command_or_query
    elif isinstance(command_or_query, Command | Query):
        authorization = command_or_query.authorization
        request_type = type(command_or_query)
    else:
        invalid_type = type(command_or_query).__qualname__
        raise ValueError(f"No stable authorization action is configured for {invalid_type}")
    if authorization.action:
        return authorization.action
    raise ValueError(
        f"No stable authorization action is configured for {request_type.__qualname__}"
    )


async def require_authorized(
    authorizer: AuthorizationDecisionPort,
    command_or_query: object,
    facts: AuthorizationRequest,
    denied: Exception | Callable[[str | None], Exception],
) -> AuthorizationDecision:
    decision = await authorizer.evaluate(
        replace(facts, action=authorization_action_for(command_or_query))
    )
    if not isinstance(decision, AuthorizationDecision) or type(decision.allowed) is not bool:
        raise AuthorizationUnavailable("Invalid authorization decision")
    if not decision.allowed:
        raise denied if isinstance(denied, Exception) else denied(decision.reason)
    return decision


async def require_internal_authorized(
    authorizer: AuthorizationDecisionPort,
    command_or_query: object,
    denied: Exception | Callable[[str | None], Exception],
) -> AuthorizationDecision:
    return await require_authorized(
        authorizer,
        command_or_query,
        AuthorizationRequest(UUID(int=0), "", "system", subject_type="system"),
        denied,
    )
