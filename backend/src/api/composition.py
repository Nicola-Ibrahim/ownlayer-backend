"""API process composition root for the modular monolith."""

import asyncio
from collections.abc import Sequence

from dishka import AsyncContainer, Provider, make_async_container
from dishka.integrations.fastapi import FastapiProvider
from sqlalchemy.ext.asyncio import AsyncEngine

from api.core.providers import APIProvider, APISettingsProvider, RequestCredentialsProvider
from api.health.readiness import ReadinessProvider
from api.settings.config import APISettings, get_api_settings
from backend_core.authorization.opa import AuthorizationProvider
from backend_core.db.providers import DatabaseProvider
from backend_core.mediator import HandlerDiscovery
from backend_core.runtime import RuntimeContext
from backend_settings import BackendSettings
from hub import application as hub_application
from hub.infra.credentials_provider import ResourceCredentialProvider
from hub.module import HubModule
from identity import application as identity_application
from identity.module import IdentityModule
from shared.db.external import ExternalDatabase
from shared.db.settings import DatabaseSettings


def make_api_container(
    backend_settings: BackendSettings,
    database_settings: DatabaseSettings,
    *,
    api_settings: APISettings | None = None,
    engine: AsyncEngine | None = None,
    overrides: Sequence[Provider] = (),
    include_taskiq: bool = False,
    include_fastapi: bool = False,
    include_api_settings: bool = True,
) -> AsyncContainer:
    """Build API dependencies and discover each context's handlers once."""
    resolved_api_settings = api_settings
    if resolved_api_settings is None and include_api_settings:
        resolved_api_settings = get_api_settings()
    context: dict[type[object], object] = {
        BackendSettings: backend_settings,
        DatabaseSettings: database_settings,
        ExternalDatabase: ExternalDatabase(engine),
    }
    if resolved_api_settings is not None:
        context[APISettings] = resolved_api_settings
    identity_registry = HandlerDiscovery.discover(identity_application)
    hub_registry = HandlerDiscovery.discover(hub_application)
    providers: list[Provider] = [
        RuntimeContext(),
        DatabaseProvider(),
        ReadinessProvider(),
        AuthorizationProvider(),
        ResourceCredentialProvider(),
        RequestCredentialsProvider(
            None if resolved_api_settings is not None else "backend-runtime"
        ),
        HubModule(hub_registry),
        IdentityModule(identity_registry),
    ]
    if resolved_api_settings is not None:
        providers.extend(
            (
                APISettingsProvider(),
                APIProvider(),
            )
        )
    if resolved_api_settings is not None or include_fastapi:
        providers.append(FastapiProvider())
    if include_taskiq:
        from dishka.integrations.taskiq import TaskiqProvider

        providers.append(TaskiqProvider())
    return make_async_container(
        *providers,
        *overrides,
        context=context,
        lock_factory=asyncio.Lock,
    )
