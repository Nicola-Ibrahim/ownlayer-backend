"""FastAPI application, error mapping, routing and configured app factory."""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from dishka import AsyncContainer
from dishka.integrations.fastapi import setup_dishka
from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncEngine
from starlette.exceptions import HTTPException
from starlette.middleware.cors import CORSMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.types import Lifespan

from api.composition import make_api_container
from api.core.errors import (
    APPLICATION_ERRORS,
    APIError,
    error_response,
    handle_api_error,
    handle_application_error,
    handle_validation_error,
)
from api.core.middlewares.request_boundary import request_boundary
from api.core.security.request_identity import request_identity
from api.hub.infrastructure.terraform.routes import router as terraform_router
from api.router import router as api_router
from api.settings.config import APISettings, get_api_settings
from backend_settings import BackendSettings
from shared.db.settings import DatabaseSettings


def _create_http_app(
    settings: APISettings | None = None,
    *,
    customer_terraform_enabled: bool = False,
    lifespan: Lifespan[FastAPI] | None = None,
) -> FastAPI:
    """Configure FastAPI with transport middleware, errors and feature routes."""
    settings = settings or get_api_settings()
    app = FastAPI(
        title=settings.title,
        version=settings.version,
        description=settings.description,
        openapi_url=settings.openapi_url,
        docs_url=settings.docs_url,
        redoc_url=settings.redoc_url,
        lifespan=lifespan,
    )
    app.middleware("http")(request_boundary)
    if settings.trusted_hosts:
        app.add_middleware(
            TrustedHostMiddleware,
            allowed_hosts=list(settings.trusted_hosts),
        )
    if settings.allowed_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=list(settings.allowed_origins),
            allow_credentials=True,
            allow_methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
            allow_headers=[
                "Authorization",
                "Content-Type",
                "Idempotency-Key",
                "X-CSRF-Token",
            ],
        )
    app.add_exception_handler(APIError, handle_api_error)  # type: ignore[arg-type]
    app.add_exception_handler(RequestValidationError, handle_validation_error)  # type: ignore[arg-type]

    for error_type in APPLICATION_ERRORS:
        app.exception_handler(error_type)(handle_application_error)

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException) -> JSONResponse:
        return error_response(
            request,
            exc.status_code,
            "http_error",
            "Request could not be completed",
            headers=exc.headers,
        )

    app.include_router(api_router)
    if customer_terraform_enabled:
        app.include_router(
            terraform_router,
            prefix="/api/v1",
            dependencies=[Depends(request_identity)],
        )
    return app


def create_app(
    backend_settings: BackendSettings | None = None,
    *,
    database_settings: DatabaseSettings | None = None,
    engine: AsyncEngine | None = None,
    container: AsyncContainer | None = None,
    api_settings: APISettings | None = None,
) -> FastAPI:
    """Build the HTTP app and API container; injected resources stay caller-owned."""
    resolved_api_settings = api_settings or get_api_settings()
    resolved_backend_settings = backend_settings or BackendSettings()  # type: ignore[call-arg]
    owns_container = container is None
    api_container = container or make_api_container(
        resolved_backend_settings,
        database_settings or DatabaseSettings(),  # type: ignore[call-arg]
        api_settings=resolved_api_settings,
        engine=engine,
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
        try:
            if owns_container:
                await api_container.get(AsyncEngine)
            yield
        finally:
            if owns_container:
                await api_container.close()

    app = _create_http_app(
        resolved_api_settings,
        customer_terraform_enabled=resolved_backend_settings.terraform_execution_enabled,
        lifespan=lifespan,
    )
    setup_dishka(api_container, app)
    return app
