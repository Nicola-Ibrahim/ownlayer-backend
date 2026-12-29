"""Private API entry point for authenticated Worker verification context only."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from dishka.integrations.fastapi import setup_dishka
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncEngine

from api.composition import make_api_container
from api.internal_server_verification import WorkerContextSettings, router
from api.settings.config import get_api_settings
from backend_settings import BackendSettings
from shared.db.settings import DatabaseSettings

backend = BackendSettings()  # type: ignore[call-arg]
api_settings = get_api_settings()
container = make_api_container(backend, DatabaseSettings(), api_settings=api_settings)  # type: ignore[call-arg]
_worker_context_settings = WorkerContextSettings()  # type: ignore[call-arg]


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    await container.get(AsyncEngine)
    try:
        yield
    finally:
        await container.close()


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.include_router(router)
setup_dishka(container, app)
