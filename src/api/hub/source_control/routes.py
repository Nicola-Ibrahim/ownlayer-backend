"""Compose GitHub connection, repository, source and webhook routes."""

from fastapi import APIRouter

from api.hub.source_control.connections import router as connections_router
from api.hub.source_control.preparations import router as preparations_router
from api.hub.source_control.repositories import router as repositories_router
from api.hub.source_control.webhooks import router as github_webhooks_router

router = APIRouter(tags=["source control"])
router.include_router(github_webhooks_router)
router.include_router(connections_router)
router.include_router(repositories_router)
router.include_router(preparations_router)
