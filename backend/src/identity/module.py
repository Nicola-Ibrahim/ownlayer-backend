"""Identity bounded-context Dishka module."""

from dishka import AsyncContainer, Provider, Scope, alias, from_context, provide

from backend_core.authorization.contracts import RequestCredentials
from backend_core.mediator import HandlerRegistry
from backend_settings import BackendSettings
from identity.application.interfaces.invitations import BetaInvitationRepository
from identity.application.interfaces.security import PasswordHasher, TokenGenerator, TokenHasher
from identity.application.interfaces.session_tokens import SessionTokenIssuer, SessionTokenVerifier
from identity.application.interfaces.sessions import SessionRepository
from identity.application.interfaces.users import UserRepository
from identity.contracts import (
    AuthenticatedPrincipal,
    IdentitySessionAuthority,
    IdentityUserDirectory,
)
from identity.contracts import IdentityFacade as IdentityFacadeContract
from identity.infra.authority import (
    SQLAlchemyIdentitySessionAuthority,
    SQLAlchemyIdentityUserDirectory,
)
from identity.infra.facade import IdentityFacade
from identity.infra.persistence.repositories.invitations import SQLAlchemyBetaInvitationRepository
from identity.infra.persistence.repositories.sessions import SQLAlchemySessionRepository
from identity.infra.persistence.repositories.users import SQLAlchemyUserRepository
from identity.infra.security.jwt import JwtSessionTokens
from identity.infra.security.opaque_secrets import PepperedTokenHasher, SecureTokenGenerator
from identity.infra.security.passwords import Argon2idPasswordHasher


class IdentityModule(Provider):
    """Register Identity services and decorated application handlers.

    Handlers and repositories resolve in the ACTION transaction from
    ``shared.db``.
    """

    def __init__(self, registry: HandlerRegistry) -> None:
        super().__init__(scope=Scope.ACTION)
        self._registry = registry
        for handler in dict.fromkeys(item.handler_type for item in registry.handlers.values()):
            self.provide(handler, provides=handler)

    authenticated_principal = from_context(AuthenticatedPrincipal, scope=Scope.ACTION)

    session_token_issuer = alias(JwtSessionTokens, provides=SessionTokenIssuer)
    session_token_verifier = alias(JwtSessionTokens, provides=SessionTokenVerifier)
    password_hasher = provide(Argon2idPasswordHasher, provides=PasswordHasher, scope=Scope.APP)
    token_generator = provide(SecureTokenGenerator, provides=TokenGenerator, scope=Scope.APP)
    user_repository = provide(
        SQLAlchemyUserRepository,
        provides=UserRepository,
        scope=Scope.ACTION,
    )
    beta_invitation_repository = provide(
        SQLAlchemyBetaInvitationRepository,
        provides=BetaInvitationRepository,
        scope=Scope.ACTION,
    )
    session_repository = provide(
        SQLAlchemySessionRepository,
        provides=SessionRepository,
        scope=Scope.ACTION,
    )
    identity_user_directory = provide(
        SQLAlchemyIdentityUserDirectory,
        provides=IdentityUserDirectory,
        scope=Scope.ACTION,
    )
    identity_session_authority = provide(
        SQLAlchemyIdentitySessionAuthority,
        provides=IdentitySessionAuthority,
        scope=Scope.ACTION,
    )

    @provide(scope=Scope.APP)
    def session_tokens(self, settings: BackendSettings) -> JwtSessionTokens:
        return JwtSessionTokens(settings.token_pepper.get_secret_value())

    @provide(scope=Scope.APP)
    def hasher(self, settings: BackendSettings) -> TokenHasher:
        return PepperedTokenHasher(settings.token_pepper.get_secret_value())


class IdentityFacadeProvider(Provider):
    def __init__(self, registry: HandlerRegistry) -> None:
        super().__init__()
        self._registry = registry

    @provide(scope=Scope.REQUEST, provides=IdentityFacadeContract)
    def facade(self, container: AsyncContainer, credentials: RequestCredentials) -> IdentityFacade:
        return IdentityFacade(container, credentials, self._registry)
