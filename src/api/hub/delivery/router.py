"""Compose project-scoped delivery capability routes."""

from fastapi import APIRouter

from api.hub.delivery.builds.routes import progress_router as build_progress_router
from api.hub.delivery.builds.routes import router as builds_router
from api.hub.delivery.deployments.routes import progress_router as deployment_progress_router
from api.hub.delivery.deployments.routes import router as deployments_router
from api.hub.delivery.workflows.routes import router as workflows_router

router = APIRouter(prefix="/projects/{project_id}", tags=["delivery"])
router.include_router(builds_router)
router.include_router(deployments_router)
router.include_router(workflows_router)
router.include_router(deployment_progress_router)
router.include_router(build_progress_router)
