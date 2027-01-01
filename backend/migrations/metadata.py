"""Register the complete application schema for Alembic."""

from sqlalchemy import MetaData

from hub.infra.persistence.delivery.application_deployment_models import (
    ApplicationDeploymentRow as _application_deployment_row,
)
from hub.infra.persistence.delivery.image_build_models import ImageBuildRow as _image_build_row
from hub.infra.persistence.environments import models as _environments
from hub.infra.persistence.infrastructure import models as _infrastructure
from hub.infra.persistence.onboarding import models as _onboarding
from hub.infra.persistence.organizations import models as _organizations
from hub.infra.persistence.projects import models as _projects
from hub.infra.persistence.resources import models as _resources
from hub.infra.persistence.services import models as _services
from hub.infra.persistence.source_control import models as _source_control
from hub.infra.persistence.source_control import operation_models as _source_operations
from hub.infra.persistence.source_control import preparation_models as _source_preparation
from identity.infra.persistence.models import session as _identity_sessions
from identity.infra.persistence.models import user as _identity_users
from migrations.worker_metadata import register_worker_tables
from shared.db.base import Base
from shared.outbox import model as _outbox_models


def registered_metadata() -> MetaData:
    """Return all application tables after importing their authoritative mappings."""
    _ = (
        _image_build_row,
        _application_deployment_row,
        _environments,
        _infrastructure,
        _onboarding,
        _organizations,
        _projects,
        _resources,
        _services,
        _source_control,
        _source_operations,
        _source_preparation,
        _identity_sessions,
        _identity_users,
        _outbox_models,
    )
    register_worker_tables(Base.metadata)
    return Base.metadata
