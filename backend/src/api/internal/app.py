"""Private API entry point for authenticated Worker execution requests."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from dishka.integrations.fastapi import setup_dishka
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncEngine

from api.composition import make_api_container
from api.internal.auth import WorkerContextSettings
from api.internal.delivery import router as delivery_router
from api.internal.hosting import router as hosting_router
from api.internal.resources import router as resources_router
from api.internal.server_verification import router as verification_router
from api.internal.source_control import router as source_control_router
from backend_settings import BackendSettings
from shared.db.settings import DatabaseSettings

backend = BackendSettings()  # type: ignore[call-arg]
container = make_api_container(
    backend,
    DatabaseSettings(),  # type: ignore[call-arg]
    include_api_settings=False,
    include_fastapi=True,
)
WorkerContextSettings()


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    await container.get(AsyncEngine)
    try:
        yield
    finally:
        await container.close()


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.include_router(verification_router)
app.include_router(resources_router)
app.include_router(source_control_router)
app.include_router(hosting_router)
app.include_router(delivery_router)
setup_dishka(container, app)
