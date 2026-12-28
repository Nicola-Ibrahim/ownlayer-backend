"""Import every shared schema mapping into the single SQLAlchemy registry."""

from sqlalchemy import MetaData

from shared.infra.persistence.base import Base
from shared.infra.persistence.hub.delivery import build_models as _build_models
from shared.infra.persistence.hub.delivery import deployment_models as _deployment_models
from shared.infra.persistence.hub.delivery import mapping as _delivery_mapping
from shared.infra.persistence.hub.environments import models as _environments
from shared.infra.persistence.hub.infrastructure import models as _infrastructure
from shared.infra.persistence.hub.onboarding import models as _onboarding
from shared.infra.persistence.hub.organizations import models as _organizations
from shared.infra.persistence.hub.projects import models as _projects
from shared.infra.persistence.hub.resources import models as _resources
from shared.infra.persistence.hub.services import models as _services
from shared.infra.persistence.hub.source_control import models as _source_control
from shared.infra.persistence.hub.source_control import (
    operation_models as _source_control_operations,
)
from shared.infra.persistence.hub.source_control import (
    preparation_models as _source_preparation,
)
from shared.infra.persistence.identity import session as _identity_sessions
from shared.infra.persistence.identity import user as _identity_users
from shared.outbox import model as _outbox_models


def registered_metadata() -> MetaData:
    """Return the application metadata after loading all table definitions."""
    _ = (
        _delivery_mapping,
        _deployment_models,
        _build_models,
        _environments,
        _infrastructure,
        _onboarding,
        _organizations,
        _projects,
        _resources,
        _services,
        _source_control,
        _source_control_operations,
        _source_preparation,
        _identity_sessions,
        _identity_users,
        _outbox_models,
    )
    return Base.metadata
