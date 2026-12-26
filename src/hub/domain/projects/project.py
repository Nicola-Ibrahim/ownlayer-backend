"""Organization-owned project identity and environment definitions."""

import re
from dataclasses import dataclass, replace
from uuid import UUID

from hub.domain.errors import DomainError
from hub.domain.projects.environment import (
    Environment,
    EnvironmentDomain,
    EnvironmentLifetime,
    EnvironmentName,
)

_NAME = re.compile(r"[A-Za-z0-9_-]{1,100}\Z")


@dataclass(frozen=True, slots=True)
class ProjectName:
    value: str

    def __post_init__(self) -> None:
        if not isinstance(self.value, str) or not _NAME.fullmatch(self.value):
            raise DomainError("Project name is invalid.")


@dataclass(frozen=True, slots=True)
class Project:
    id: UUID
    organization_id: UUID
    name: ProjectName
    environments: tuple[Environment, ...]

    def __post_init__(self) -> None:
        if (
            not isinstance(self.id, UUID)
            or not isinstance(self.organization_id, UUID)
            or not isinstance(self.name, ProjectName)
        ):
            raise DomainError("Project identity and name are invalid.")
        if not isinstance(self.environments, tuple) or any(
            not isinstance(item, Environment) for item in self.environments
        ):
            raise DomainError("Project environments must be an immutable tuple of environments.")
        if len({item.name for item in self.environments}) != len(self.environments):
            raise DomainError("Project environments must be unique.")
        if self.environments:
            self.validate_environment_names(tuple(item.name for item in self.environments))
        if any(item.project_id != self.id for item in self.environments):
            raise DomainError("Project environments must belong to this project.")
        if len({item.id for item in self.environments}) != len(self.environments):
            raise DomainError("Project environment identities must be unique.")
        assigned_servers = tuple(
            item.customer_server_id for item in self.environments if item.customer_server_id
        )
        if len(set(assigned_servers)) != len(assigned_servers):
            raise DomainError("A customer server can host only one persistent project environment.")

    @classmethod
    def register(
        cls,
        *,
        project_id: UUID,
        organization_id: UUID,
        name: ProjectName,
        environment_names: tuple[EnvironmentName, ...],
        environment_ids: tuple[UUID, ...],
    ) -> "Project":
        names = cls.validate_environment_names(environment_names)
        if len(environment_ids) != len(names):
            raise DomainError("Each project environment requires an identity.")
        environments = tuple(
            Environment(environment_id, project_id, environment_name)
            for environment_id, environment_name in zip(environment_ids, names, strict=True)
        )
        return cls(project_id, organization_id, name, environments)

    @classmethod
    def create(cls, *, project_id: UUID, organization_id: UUID, name: ProjectName) -> "Project":
        """Create an organization-owned project before adding environments or services."""
        return cls(project_id, organization_id, name, ())

    @staticmethod
    def validate_environment_names(
        values: tuple[str | EnvironmentName, ...],
    ) -> tuple[EnvironmentName, ...]:
        names = tuple(
            value if isinstance(value, EnvironmentName) else EnvironmentName(value)
            for value in values
        )
        if not 1 <= len(names) <= 20:
            raise DomainError("Project must define between 1 and 20 environments.")
        if len({item.value for item in names}) != len(names):
            raise DomainError("Project environments must be unique.")
        return names

    def rename(self, name: ProjectName) -> "Project":
        return replace(self, name=name)

    def set_environment_maximum_lifetime(
        self, *, environment_id: UUID, maximum_lifetime_seconds: int
    ) -> "Project":
        if not isinstance(environment_id, UUID):
            raise DomainError("Environment identity is invalid.")
        environment = next((item for item in self.environments if item.id == environment_id), None)
        if environment is None:
            raise DomainError("Environment is not part of this project.")
        updated = environment.set_maximum_lifetime(maximum_lifetime_seconds)
        if updated == environment:
            return self
        return replace(
            self,
            environments=tuple(
                updated if item.id == environment_id else item for item in self.environments
            ),
        )

    def add_environment(self, environment: Environment) -> "Project":
        if not isinstance(environment, Environment) or environment.project_id != self.id:
            raise DomainError("Environment must belong to this project.")
        if len(self.environments) >= 20:
            raise DomainError("Project cannot define more than 20 environments.")
        if any(current.name == environment.name for current in self.environments):
            raise DomainError(
                "An environment with this name already exists in the project.",
                code="environment_name_conflict",
            )
        if any(current.id == environment.id for current in self.environments):
            raise DomainError("Project environment identity or name is already in use.")
        return replace(self, environments=(*self.environments, environment))

    def set_environment_lifetime(
        self,
        *,
        environment_id: UUID,
        lifetime: EnvironmentLifetime,
        maximum_lifetime_seconds: int | None,
    ) -> "Project":
        if not isinstance(environment_id, UUID):
            raise DomainError("Environment identity is invalid.")
        environment = next((item for item in self.environments if item.id == environment_id), None)
        if environment is None:
            raise DomainError("Environment is not part of this project.")
        updated = environment.set_lifetime(lifetime)
        if lifetime is EnvironmentLifetime.EPHEMERAL:
            if maximum_lifetime_seconds is None:
                raise DomainError("Ephemeral environments require a maximum lifetime.")
            updated = Environment(
                updated.id,
                updated.project_id,
                updated.name,
                maximum_lifetime_seconds,
                lifetime,
            )
        elif maximum_lifetime_seconds is not None:
            raise DomainError("Persistent environments cannot have an automatic lifetime.")
        if updated == environment:
            return self
        return replace(
            self,
            environments=tuple(
                updated if item.id == environment_id else item for item in self.environments
            ),
        )

    def assign_environment_hosting(
        self,
        *,
        environment_id: UUID,
        customer_server_id: UUID,
        domain: EnvironmentDomain,
    ) -> "Project":
        if not isinstance(environment_id, UUID) or not isinstance(customer_server_id, UUID):
            raise DomainError("Environment hosting identities are invalid.")
        environment = next((item for item in self.environments if item.id == environment_id), None)
        if environment is None:
            raise DomainError("Environment is not part of this project.")
        if any(
            item.id != environment_id and item.customer_server_id == customer_server_id
            for item in self.environments
        ):
            raise DomainError("A customer server can host only one project environment.")
        updated = environment.assign_customer_server(server_id=customer_server_id, domain=domain)
        if updated == environment:
            return self
        return replace(
            self,
            environments=tuple(
                updated if item.id == environment_id else item for item in self.environments
            ),
        )
