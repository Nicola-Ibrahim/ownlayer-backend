"""A deployable service and immutable accepted configuration snapshots."""

from dataclasses import dataclass
from uuid import UUID

from hub.domain.delivery.specification import DeploymentSpecification
from hub.domain.errors import DomainError


@dataclass(frozen=True, slots=True)
class ServiceConfigurationSnapshot:
    service_id: UUID
    project_id: UUID
    source_repository_id: UUID
    revision: int
    specification: DeploymentSpecification

    def __post_init__(self) -> None:
        if any(
            not isinstance(value, UUID)
            for value in (self.service_id, self.project_id, self.source_repository_id)
        ):
            raise DomainError("Service configuration snapshot identities are invalid.")
        if (
            isinstance(self.revision, bool)
            or not isinstance(self.revision, int)
            or self.revision < 1
        ):
            raise DomainError("Service configuration revision is invalid.")
        if not isinstance(self.specification, DeploymentSpecification):
            raise DomainError("Service configuration snapshot is invalid.")


@dataclass(frozen=True, slots=True)
class Service:
    """Stable project service configuration, independent of preview instances."""

    id: UUID
    project_id: UUID
    source_repository_id: UUID
    configuration_revision: int
    specification: DeploymentSpecification

    def __post_init__(self) -> None:
        if any(
            not isinstance(value, UUID)
            for value in (self.id, self.project_id, self.source_repository_id)
        ):
            raise DomainError("Service identities are invalid.")
        if (
            isinstance(self.configuration_revision, bool)
            or not isinstance(self.configuration_revision, int)
            or self.configuration_revision < 1
        ):
            raise DomainError("Service configuration revision is invalid.")
        if not isinstance(self.specification, DeploymentSpecification):
            raise DomainError("Service configuration is invalid.")

    def revise(
        self,
        *,
        source_repository_id: UUID,
        specification: DeploymentSpecification,
    ) -> Service:
        if not isinstance(source_repository_id, UUID):
            raise DomainError("Service source repository identity is invalid.")
        if not isinstance(specification, DeploymentSpecification):
            raise DomainError("Service configuration is invalid.")
        if (
            source_repository_id == self.source_repository_id
            and specification == self.specification
        ):
            return self
        return Service(
            id=self.id,
            project_id=self.project_id,
            source_repository_id=source_repository_id,
            configuration_revision=self.configuration_revision + 1,
            specification=specification,
        )

    def accept_configuration(self) -> ServiceConfigurationSnapshot:
        """Pin the current immutable configuration for a build or deployment."""
        return ServiceConfigurationSnapshot(
            service_id=self.id,
            project_id=self.project_id,
            source_repository_id=self.source_repository_id,
            revision=self.configuration_revision,
            specification=self.specification,
        )
