"""Process-neutral context and cross-context provider registrations."""

from dishka import Provider, Scope, from_context

from backend_settings import BackendSettings
from shared.db.providers import ExternalDatabase
from shared.db.settings import DatabaseSettings


class RuntimeContext(Provider):
    def __init__(self) -> None:
        super().__init__(scope=Scope.APP)

    backend_settings = from_context(BackendSettings)
    database_settings = from_context(DatabaseSettings)
    database = from_context(ExternalDatabase)
