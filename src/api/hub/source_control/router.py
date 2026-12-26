"""Compose source-control connection, repository and preparation routes."""

from fastapi import APIRouter

from api.hub.source_control.connections.routes import router as connections_router
from api.hub.source_control.preparations.routes import router as preparations_router
from api.hub.source_control.repositories.routes import router as repositories_router

router = APIRouter(tags=["source control"])
router.include_router(connections_router)
router.include_router(repositories_router)
router.include_router(preparations_router)
