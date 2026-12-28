"""Aggregate ORM metadata for Alembic schema operations."""

from sqlalchemy import MetaData

from hub.infra.persistence.delivery import build_models as _build_models
from hub.infra.persistence.delivery import deployment_models as _deployment_models
from hub.infra.persistence.environments import models as _environment_models
from hub.infra.persistence.infrastructure import models as _infrastructure_models
from hub.infra.persistence.onboarding import models as _onboarding_models
from hub.infra.persistence.organizations import models as _organization_models
from hub.infra.persistence.projects import models as _project_models
from hub.infra.persistence.resources import models as _platform_models
from hub.infra.persistence.services import models as _service_models
from hub.infra.persistence.source_control import models as _source_control_models
from hub.infra.persistence.source_control import operation_models as _external_source_models
from hub.infra.persistence.source_control import preparation_models as _source_preparation_models
from identity.infra.persistence.models import session as _identity_sessions
from identity.infra.persistence.models import user as _identity_users
from shared.infra.persistence.base import Base
from shared.outbox import model as _outbox_models


def registered_metadata() -> MetaData:
    """Import every mapping owner and return their shared metadata."""
    # Keep explicit references so imports remain intentional and discoverable.
    _ = (
        _identity_sessions,
        _identity_users,
        _platform_models,
        _service_models,
        _source_preparation_models,
        _project_models,
        _organization_models,
        _onboarding_models,
        _source_control_models,
        _infrastructure_models,
        _build_models,
        _deployment_models,
        _environment_models,
        _external_source_models,
        _outbox_models,
    )
    return Base.metadata
