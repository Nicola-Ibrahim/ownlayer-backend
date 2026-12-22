"""Compose project delivery routers."""

from fastapi import APIRouter

from api.hub.delivery.builds import router as builds_router
from api.hub.delivery.deployments import router as deployments_router
from api.hub.delivery.progress import router as progress_router
from api.hub.delivery.workflows import router as workflows_router

router = APIRouter(prefix="/projects/{project_id}", tags=["delivery"])
router.include_router(builds_router)
router.include_router(deployments_router)
router.include_router(workflows_router)
router.include_router(progress_router)
