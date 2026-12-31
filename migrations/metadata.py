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
from shared.db.base import Base
from shared.outbox import model as _outbox_models
from worker.persistence import deployment_execution as _worker_deployments
from worker.persistence import image_build_execution as _worker_image_build
from worker.persistence import resource_execution_models as _worker_resources
from worker.persistence import server_configuration as _worker_server_configuration
from worker.persistence import server_verification as _worker_server_verification
from worker.persistence import terraform_execution as _worker_terraform
from worker.persistence.base import WorkerBase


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
        _worker_resources,
        _worker_image_build,
        _worker_deployments,
        _worker_server_configuration,
        _worker_server_verification,
        _worker_terraform,
    )
    for table in WorkerBase.metadata.sorted_tables:
        if table.name not in Base.metadata.tables:
            table.to_metadata(Base.metadata)
    return Base.metadata
