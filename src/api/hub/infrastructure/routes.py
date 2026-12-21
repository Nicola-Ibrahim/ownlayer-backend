"""Compose organization infrastructure capability routes."""

from fastapi import APIRouter

from api.hub.infrastructure.servers import router as servers_router
from api.hub.infrastructure.terraform import router as terraform_router

__all__ = ["router", "terraform_router"]

router = APIRouter()
router.include_router(servers_router)
