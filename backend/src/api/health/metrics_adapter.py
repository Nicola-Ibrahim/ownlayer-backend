import hmac

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from api.core.errors import APIError
from api.health.metrics import OperationalMetrics
from api.settings.config import APISettings
from backend_settings import BackendSettings
from hub.infra.observability.metrics import render_metrics


class DatabaseOperationalMetrics(OperationalMetrics):
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        api_settings: APISettings,
        backend_settings: BackendSettings,
    ) -> None:
        self.sessions = sessions
        self.api_settings = api_settings
        self.backend_settings = backend_settings

    async def render(self, authorization: str | None, client_host: str) -> str:
        if self.api_settings.metrics_token is not None:
            expected = "Bearer " + self.api_settings.metrics_token.get_secret_value()
            if authorization is None or not hmac.compare_digest(authorization, expected):
                raise APIError(
                    401, "metrics_authentication_required", "Metrics authentication required"
                )
        elif self.backend_settings.environment == "server" or client_host not in {
            "127.0.0.1",
            "::1",
            "localhost",
        }:
            raise APIError(403, "metrics_forbidden", "Metrics are private")
        async with self.sessions() as session:
            return await render_metrics(session)
