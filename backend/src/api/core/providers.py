"""HTTP-only dependencies contributed by the API process."""

from dishka import Provider, Scope, from_context, provide

from api.health.metrics import OperationalMetrics
from api.health.metrics_adapter import DatabaseOperationalMetrics
from api.settings.config import APISettings, BrowserCookiePolicy
from backend_core.authorization.contracts import RequestCredentials


class APISettingsProvider(Provider):
    def __init__(self) -> None:
        super().__init__(scope=Scope.APP)

    api_settings = from_context(APISettings)


class APIProvider(Provider):
    operational_metrics = provide(
        DatabaseOperationalMetrics,
        provides=OperationalMetrics,
        scope=Scope.APP,
    )

    @provide(scope=Scope.APP)
    def browser_cookie_policy(self, settings: APISettings) -> BrowserCookiePolicy:
        return BrowserCookiePolicy(
            secure=settings.cookie_secure,
            allowed_origins=settings.allowed_origins,
        )


class RequestCredentialsProvider(Provider):
    def __init__(self, trusted_source: str | None = None) -> None:
        super().__init__()
        self._trusted_source = trusted_source

    @provide(scope=Scope.REQUEST)
    def request_credentials(self) -> RequestCredentials:
        return RequestCredentials(trusted_source=self._trusted_source)
