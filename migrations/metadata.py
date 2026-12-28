"""Aggregate ORM metadata for Alembic schema operations."""

from sqlalchemy import MetaData

from hub.infra.persistence.models import build as _build_models
from hub.infra.persistence.models import deployments as _deployment_models
from hub.infra.persistence.models import environments as _environment_models
from hub.infra.persistence.models import external_source_operations as _external_source_models
from hub.infra.persistence.models import infrastructure as _infrastructure_models
from hub.infra.persistence.models import onboarding as _onboarding_models
from hub.infra.persistence.models import organizations as _organization_models
from hub.infra.persistence.models import project as _project_models
from hub.infra.persistence.models import resources as _platform_models
from hub.infra.persistence.models import services as _service_models
from hub.infra.persistence.models import source_control as _source_control_models
from hub.infra.persistence.models import source_preparation as _source_preparation_models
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
