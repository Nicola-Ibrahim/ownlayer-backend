"""Authorization checks that must share an ACTION transaction with Hub persistence."""

from typing import Any

from dishka import AsyncContainer

from hub.authorization import authorize_operation
from hub.infra.persistence.authorization_facts import AuthorizationFactsReader
from identity.contracts import (
    AuthenticatedPrincipal,
    IdentityAuthenticationRejected,
    IdentitySessionAuthority,
)
from shared.authorization.credentials import RequestCredentials, SessionCredentials
from shared.authorization.interfaces import (
    AuthenticationRequired,
    AuthorizationDecisionPort,
)
from shared.mediator import Command, Query


async def authorize_protected_operation(
    action: AsyncContainer,
    operation: Command[Any] | Query[Any],
    *,
    principal: AuthenticatedPrincipal,
    credentials: RequestCredentials,
) -> Command[Any] | Query[Any]:
    """Revalidate the browser session and OPA decision in the current ACTION."""
    session = credentials.identity
    if not isinstance(session, SessionCredentials) or session.session_token is None:
        raise AuthenticationRequired()

    authority = await action.get(IdentitySessionAuthority)
    try:
        await authority.authenticate(
            principal,
            session.session_token,
            csrf_required=session.csrf_required,
            csrf_token=session.csrf_token,
            lock_for_mutation=session.lock_session,
        )
    except IdentityAuthenticationRejected as error:
        raise AuthenticationRequired() from error

    facts_reader = await action.get(AuthorizationFactsReader)
    authorizer = await action.get(AuthorizationDecisionPort)
    facts = await facts_reader.read(subject_id=principal.user_id, operation=operation)
    return await authorize_operation(operation, facts, authorizer)
