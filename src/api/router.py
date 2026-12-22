"""Top-level API routes grouped by health and bounded context."""

from fastapi import APIRouter, Depends

from api.core.security.request_identity import request_identity
from api.health.metrics import router as metrics_router
from api.health.routes import router as health_router
from api.hub.catalog.routes import router as catalog_router
from api.hub.delivery.routes import router as delivery_router
from api.hub.environments.routes import router as environments_router
from api.hub.hosting.routes import router as onboarding_router
from api.hub.infrastructure.routes import router as infrastructure_router
from api.hub.operations.routes import router as operations_router
from api.hub.organizations.routes import router as organizations_router
from api.hub.projects.routes import router as projects_router
from api.hub.resources.routes import router as resources_router
from api.hub.services.routes import router as services_router
from api.hub.source_control.routes import router as source_control_router
from api.hub.source_control.webhooks import router as github_webhooks_router
from api.identity.authentication.routes import (
    router as authentication_router,
)
from api.identity.authentication.routes import (
    standalone_router as standalone_authentication_router,
)
from api.identity.profile.routes import router as profile_router
from api.identity.sessions.routes import router as sessions_router

router = APIRouter()
router.include_router(health_router)
router.include_router(metrics_router)
router.include_router(standalone_authentication_router, prefix="/api/v1")
router.include_router(github_webhooks_router, prefix="/api/v1")

identity_router = APIRouter(
    prefix="/api/v1",
    dependencies=[Depends(request_identity)],
)
identity_router.include_router(authentication_router)
identity_router.include_router(profile_router)
identity_router.include_router(sessions_router)
router.include_router(identity_router)

hub_router = APIRouter(prefix="/api/v1", dependencies=[Depends(request_identity)])
hub_router.include_router(projects_router)
hub_router.include_router(organizations_router)
hub_router.include_router(source_control_router)
hub_router.include_router(infrastructure_router)
hub_router.include_router(onboarding_router)
hub_router.include_router(delivery_router)
hub_router.include_router(environments_router)
hub_router.include_router(catalog_router)
hub_router.include_router(resources_router)
hub_router.include_router(services_router)
hub_router.include_router(operations_router)
router.include_router(hub_router)
