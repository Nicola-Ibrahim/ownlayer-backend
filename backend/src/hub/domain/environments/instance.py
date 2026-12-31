"""Lifecycle of one isolated, project-owned environment instance."""

import re
from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum
from uuid import UUID

from hub.domain.delivery.source_revision import SourceRevision
from hub.domain.delivery.specification import DatabaseDependency, DeploymentSpecification
from hub.domain.errors import DomainError, TransitionViolation
from hub.domain.execution.policy import require_current_generation
from hub.domain.projects.environment import Environment

_FAILURE_CODE = re.compile(r"[a-z][a-z0-9_]{0,79}\Z")
_DATABASE_VERSION = re.compile(r"[0-9]{1,3}(?:\.[0-9]{1,3})?\Z")


def _aware(value: datetime, field: str) -> None:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise DomainError(f"Environment instance {field} must be timezone-aware.")


class EnvironmentInstanceStatus(StrEnum):
    REQUESTED = "requested"
    BUILDING = "building"
    PREPARING = "preparing"
    READY = "ready"
    FAILED = "failed"
    DELETING = "deleting"
    DELETED = "deleted"


@dataclass(frozen=True, slots=True)
class EnvironmentDependency:
    id: UUID
    project_id: UUID
    environment_id: UUID

    def __post_init__(self) -> None:
        if not all(
            isinstance(value, UUID) for value in (self.id, self.project_id, self.environment_id)
        ):
            raise DomainError("Environment dependency identities must be UUIDs.")


@dataclass(frozen=True, slots=True)
class EnvironmentInstance:
    id: UUID
    project_id: UUID
    definition_id: UUID
    owner_id: UUID
    source_repository_id: UUID | None
    source_revision: SourceRevision | None
    build_id: UUID | None
    build_ready: bool
    pull_request_number: int | None
    database_version: str | None
    resource_ids: tuple[UUID, ...]
    deployment_ids: tuple[UUID, ...]
    ready_resource_ids: frozenset[UUID]
    ready_deployment_ids: frozenset[UUID]
    pending_resource_cleanup_ids: frozenset[UUID]
    pending_deployment_cleanup_ids: frozenset[UUID]
    status: EnvironmentInstanceStatus
    generation: int
    version: int
    created_at: datetime
    expires_at: datetime
    completed_at: datetime | None = None
    cleanup_requested_at: datetime | None = None
    failure_code: str | None = None
    deployment_specification: DeploymentSpecification | None = None

    def __post_init__(self) -> None:
        if any(
            not isinstance(value, UUID)
            for value in (self.id, self.project_id, self.definition_id, self.owner_id)
        ):
            raise DomainError("Environment instance identities must be UUIDs.")
        if (self.source_repository_id is None) != (self.source_revision is None):
            raise DomainError(
                "Environment source repository and revision must be supplied together."
            )
        if self.source_repository_id is not None and not isinstance(
            self.source_repository_id, UUID
        ):
            raise DomainError("Environment source repository identity is invalid.")
        if self.source_revision is not None and not isinstance(
            self.source_revision, SourceRevision
        ):
            raise DomainError("Environment source revision is invalid.")
        if self.build_id is not None and not isinstance(self.build_id, UUID):
            raise DomainError("Environment build identity is invalid.")
        if self.build_id is not None and self.source_repository_id is None:
            raise DomainError("An environment build must have a pinned repository source.")
        if self.pull_request_number is not None and (
            isinstance(self.pull_request_number, bool)
            or not isinstance(self.pull_request_number, int)
            or self.pull_request_number < 1
            or self.build_id is None
            or self.source_repository_id is None
        ):
            raise DomainError("Preview pull request identity is invalid.")
        if self.database_version is not None and (
            not isinstance(self.database_version, str)
            or not _DATABASE_VERSION.fullmatch(self.database_version)
        ):
            raise DomainError("Environment database dependency version is invalid.")
        if not isinstance(self.build_ready, bool) or (self.build_id is None and self.build_ready):
            raise DomainError("Environment build readiness is invalid.")
        if (
            not isinstance(self.resource_ids, tuple)
            or any(not isinstance(value, UUID) for value in self.resource_ids)
            or len(set(self.resource_ids)) != len(self.resource_ids)
        ):
            raise DomainError("Environment resource references must be unique UUIDs.")
        if self.database_version is not None and len(self.resource_ids) != 1:
            raise DomainError("A configured PostgreSQL dependency requires one resource reference.")
        if self.deployment_specification is not None:
            specification = self.deployment_specification
            if (
                not isinstance(specification, DeploymentSpecification)
                or self.build_id is None
                or self.pull_request_number is None
                or not specification.preview_enabled
            ):
                raise DomainError("Preview deployment configuration is invalid.")
            expected_dependencies = (
                (DatabaseDependency("postgres", self.database_version),)
                if self.database_version is not None
                else ()
            )
            secret_variables = tuple(
                variable
                for variable in specification.environment
                if variable.secret_reference is not None
            )
            if (
                specification.dependencies != expected_dependencies
                or (
                    self.database_version is not None
                    and (
                        len(secret_variables) != 1
                        or secret_variables[0].name != "DATABASE_URL"
                        or secret_variables[0].secret_reference is None
                        or secret_variables[0].secret_reference.id not in self.resource_ids
                    )
                )
                or (self.database_version is None and secret_variables)
            ):
                raise DomainError("Preview deployment dependencies do not match the environment.")
        if (
            not isinstance(self.deployment_ids, tuple)
            or any(not isinstance(value, UUID) for value in self.deployment_ids)
            or len(set(self.deployment_ids)) != len(self.deployment_ids)
        ):
            raise DomainError("Environment deployment references must be unique UUIDs.")
        object.__setattr__(self, "resource_ids", tuple(sorted(self.resource_ids, key=str)))
        object.__setattr__(self, "deployment_ids", tuple(sorted(self.deployment_ids, key=str)))
        for observed, configured in (
            (self.ready_resource_ids, set(self.resource_ids)),
            (self.pending_resource_cleanup_ids, set(self.resource_ids)),
            (self.ready_deployment_ids, set(self.deployment_ids)),
            (self.pending_deployment_cleanup_ids, set(self.deployment_ids)),
        ):
            if not isinstance(observed, frozenset) or not observed <= configured:
                raise DomainError("Environment lifecycle facts must reference configured items.")
        if (
            self.ready_resource_ids & self.pending_resource_cleanup_ids
            or self.ready_deployment_ids & self.pending_deployment_cleanup_ids
        ):
            raise DomainError("A dependency cannot be ready and pending cleanup at the same time.")
        if not isinstance(self.status, EnvironmentInstanceStatus):
            raise DomainError("Environment instance status is invalid.")
        if (
            isinstance(self.generation, bool)
            or not isinstance(self.generation, int)
            or self.generation < 1
            or isinstance(self.version, bool)
            or not isinstance(self.version, int)
            or self.version < 0
        ):
            raise DomainError("Environment generation or version is invalid.")
        _aware(self.created_at, "creation time")
        _aware(self.expires_at, "expiration time")
        if self.expires_at <= self.created_at:
            raise DomainError("Environment expiration must follow creation.")
        if self.completed_at is not None:
            _aware(self.completed_at, "completion time")
            if self.completed_at < self.created_at:
                raise DomainError("Environment cannot complete before it was requested.")
        if self.cleanup_requested_at is not None:
            _aware(self.cleanup_requested_at, "cleanup request time")
            if self.cleanup_requested_at < self.created_at:
                raise DomainError("Environment cleanup cannot precede creation.")
        if self.failure_code is not None and (
            not isinstance(self.failure_code, str) or not _FAILURE_CODE.fullmatch(self.failure_code)
        ):
            raise DomainError("Environment failure code is invalid.")
        self._validate_lifecycle()

    @property
    def preview_deployment_is_ready(self) -> bool:
        """Whether accepted preview intent may advance to deployment creation."""
        return (
            self.deployment_specification is not None
            and self.status is EnvironmentInstanceStatus.PREPARING
            and self.build_id is not None
            and self.build_ready
            and self.ready_resource_ids == frozenset(self.resource_ids)
            and not self.deployment_ids
        )

    @classmethod
    def request(
        cls,
        *,
        instance_id: UUID,
        project_id: UUID,
        definition: Environment,
        owner_id: UUID,
        source_repository_id: UUID | None,
        source_revision: SourceRevision | None,
        build_id: UUID | None = None,
        pull_request_number: int | None = None,
        database_version: str | None = None,
        resources: tuple[EnvironmentDependency, ...],
        deployments: tuple[EnvironmentDependency, ...],
        now: datetime,
        expires_at: datetime,
        deployment_specification: DeploymentSpecification | None = None,
    ) -> EnvironmentInstance:
        _aware(now, "creation time")
        _aware(expires_at, "expiration time")
        if not isinstance(definition, Environment):
            raise DomainError("Environment definition is invalid.")
        if definition.project_id != project_id:
            raise DomainError("Environment definition must belong to the requested project.")
        if definition.maximum_lifetime_seconds is None:
            raise DomainError("Persistent environments cannot create expiring preview instances.")
        if not isinstance(resources, tuple) or not isinstance(deployments, tuple):
            raise DomainError("Environment dependencies must be immutable tuples.")
        dependencies = (*resources, *deployments)
        if any(not isinstance(item, EnvironmentDependency) for item in dependencies):
            raise DomainError("Environment dependencies are invalid.")
        if any(
            item.project_id != project_id or item.environment_id != instance_id
            for item in dependencies
        ):
            raise DomainError("Environment dependencies must belong to this project and instance.")
        if len({item.id for item in resources}) != len(resources) or len(
            {item.id for item in deployments}
        ) != len(deployments):
            raise DomainError("Environment dependency identities must be unique.")
        if expires_at > definition.maximum_expiry(now):
            raise DomainError("Environment lifetime exceeds the project policy.")
        return cls(
            id=instance_id,
            project_id=project_id,
            definition_id=definition.id,
            owner_id=owner_id,
            source_repository_id=source_repository_id,
            source_revision=source_revision,
            build_id=build_id,
            build_ready=False,
            pull_request_number=pull_request_number,
            database_version=database_version,
            resource_ids=tuple(item.id for item in resources),
            deployment_ids=tuple(item.id for item in deployments),
            ready_resource_ids=frozenset(),
            ready_deployment_ids=frozenset(),
            pending_resource_cleanup_ids=frozenset(),
            pending_deployment_cleanup_ids=frozenset(),
            status=EnvironmentInstanceStatus.REQUESTED,
            generation=1,
            version=0,
            created_at=now,
            expires_at=expires_at,
            deployment_specification=deployment_specification,
        )

    def start_build(self, *, generation: int, now: datetime) -> EnvironmentInstance:
        self._require_generation(generation)
        _aware(now, "build start time")
        if now < self.created_at or now >= self.expires_at:
            raise TransitionViolation("An inactive environment cannot begin its source build.")
        if self.status is EnvironmentInstanceStatus.BUILDING:
            return self
        if self.status is not EnvironmentInstanceStatus.REQUESTED or self.build_id is None:
            raise TransitionViolation("Environment instance cannot begin its source build.")
        return replace(
            self,
            status=EnvironmentInstanceStatus.BUILDING,
            version=self.version + 1,
        )

    def confirm_build_ready(self, *, build_id: UUID, now: datetime) -> EnvironmentInstance:
        _aware(now, "build completion time")
        if (
            self.status
            not in {EnvironmentInstanceStatus.REQUESTED, EnvironmentInstanceStatus.BUILDING}
            or self.build_id != build_id
            or now < self.created_at
            or now >= self.expires_at
        ):
            raise TransitionViolation("Build completion does not match an active environment.")
        build_only_preview_is_ready = (
            self.deployment_specification is None
            and not self.deployment_ids
            and self.ready_resource_ids == frozenset(self.resource_ids)
        )
        return replace(
            self,
            build_ready=True,
            status=(
                EnvironmentInstanceStatus.READY
                if build_only_preview_is_ready
                else EnvironmentInstanceStatus.PREPARING
            ),
            version=self.version + 1,
        )

    def start_preparation(self, *, generation: int, now: datetime) -> EnvironmentInstance:
        self._require_generation(generation)
        _aware(now, "preparation time")
        if (
            self.status is not EnvironmentInstanceStatus.REQUESTED
            or (self.build_id is not None and not self.build_ready)
            or now < self.created_at
            or now >= self.expires_at
        ):
            raise TransitionViolation("Environment instance cannot begin preparation.")
        return replace(
            self,
            status=(
                EnvironmentInstanceStatus.READY
                if self.build_id is None and not self.resource_ids and not self.deployment_ids
                else EnvironmentInstanceStatus.PREPARING
            ),
            version=self.version + 1,
        )

    def include_resource(
        self, resource: EnvironmentDependency, *, now: datetime
    ) -> EnvironmentInstance:
        return self._include_dependency(resource, deployments=False, now=now)

    def include_deployment(
        self, deployment: EnvironmentDependency, *, now: datetime
    ) -> EnvironmentInstance:
        return self._include_dependency(deployment, deployments=True, now=now)

    def _include_dependency(
        self, dependency: EnvironmentDependency, *, deployments: bool, now: datetime
    ) -> EnvironmentInstance:
        _aware(now, "dependency association time")
        if not isinstance(dependency, EnvironmentDependency):
            raise DomainError("Environment dependency is invalid.")
        if now < self.created_at or now >= self.expires_at:
            raise TransitionViolation("An inactive environment cannot accept dependencies.")
        if deployments and self.build_id is not None and not self.build_ready:
            raise TransitionViolation("An environment cannot accept a deployment before its build.")
        can_include = self.status is EnvironmentInstanceStatus.REQUESTED
        can_include_deployment = (
            deployments
            and self.status
            in {EnvironmentInstanceStatus.PREPARING, EnvironmentInstanceStatus.READY}
            and self.build_id is not None
            and self.build_ready
            and not self.deployment_ids
            and self.ready_resource_ids == frozenset(self.resource_ids)
        )
        if not can_include and not can_include_deployment:
            raise TransitionViolation("Dependencies can only join an accepting environment.")
        if dependency.project_id != self.project_id or dependency.environment_id != self.id:
            raise DomainError("Environment dependencies must belong to this project and instance.")
        identifiers = self.deployment_ids if deployments else self.resource_ids
        if dependency.id in identifiers:
            return self
        if deployments:
            return replace(
                self,
                deployment_ids=(*self.deployment_ids, dependency.id),
                status=(
                    EnvironmentInstanceStatus.PREPARING
                    if self.status is EnvironmentInstanceStatus.READY
                    else self.status
                ),
                version=self.version + 1,
            )
        return replace(
            self,
            resource_ids=(*self.resource_ids, dependency.id),
            version=self.version + 1,
        )

    def confirm_resource_ready(
        self,
        *,
        generation: int,
        resource_id: UUID,
        project_id: UUID,
        environment_id: UUID,
        now: datetime,
    ) -> EnvironmentInstance:
        self._require_ready_observation(generation, project_id, environment_id, now)
        if resource_id not in self.resource_ids:
            raise DomainError("Resource is not associated with this environment instance.")
        if resource_id in self.ready_resource_ids:
            return self
        ready = self.ready_resource_ids | {resource_id}
        return self._record_readiness(ready_resources=ready)

    def confirm_deployment_ready(
        self,
        *,
        generation: int,
        deployment_id: UUID,
        project_id: UUID,
        environment_id: UUID,
        now: datetime,
    ) -> EnvironmentInstance:
        self._require_ready_observation(generation, project_id, environment_id, now)
        if deployment_id not in self.deployment_ids:
            raise DomainError("Deployment is not associated with this environment instance.")
        if deployment_id in self.ready_deployment_ids:
            return self
        ready = self.ready_deployment_ids | {deployment_id}
        return self._record_readiness(ready_deployments=ready)

    def request_deployment_removal(
        self, *, deployment_id: UUID, now: datetime
    ) -> EnvironmentInstance:
        """Stop reporting readiness when a deployment is independently removed."""
        _aware(now, "deployment removal time")
        if not isinstance(deployment_id, UUID) or deployment_id not in self.deployment_ids:
            raise DomainError("Deployment is not associated with this environment instance.")
        if self.status in {
            EnvironmentInstanceStatus.FAILED,
            EnvironmentInstanceStatus.DELETING,
            EnvironmentInstanceStatus.DELETED,
        }:
            return self
        if self.status not in {
            EnvironmentInstanceStatus.PREPARING,
            EnvironmentInstanceStatus.READY,
        }:
            raise TransitionViolation(
                "Environment cannot remove a deployment in its current state."
            )
        if now < self.created_at:
            raise DomainError("Deployment removal cannot precede the environment request.")
        return replace(
            self,
            status=EnvironmentInstanceStatus.FAILED,
            version=self.version + 1,
            completed_at=now,
            failure_code="deployment_removal_requested",
            ready_deployment_ids=self.ready_deployment_ids - {deployment_id},
        )

    def fail(self, *, generation: int, failure_code: str, now: datetime) -> EnvironmentInstance:
        self._require_generation(generation)
        _aware(now, "failure time")
        if self.status not in {
            EnvironmentInstanceStatus.REQUESTED,
            EnvironmentInstanceStatus.BUILDING,
            EnvironmentInstanceStatus.PREPARING,
        }:
            raise TransitionViolation("Environment instance is not active and cannot fail.")
        if now < self.created_at:
            raise DomainError("Environment cannot fail before it was requested.")
        if now >= self.expires_at:
            raise TransitionViolation("An expired environment must enter cleanup.")
        return replace(
            self,
            status=EnvironmentInstanceStatus.FAILED,
            version=self.version + 1,
            completed_at=now,
            failure_code=failure_code,
        )

    def retry_build(
        self, *, build_id: UUID, failure_code: str, now: datetime
    ) -> EnvironmentInstance:
        """Reopen an environment only when its matching source build is retried."""
        _aware(now, "build retry time")
        if (
            self.status is not EnvironmentInstanceStatus.FAILED
            or self.build_id != build_id
            or self.build_ready
            or self.deployment_ids
            or self.ready_deployment_ids
            or self.pending_resource_cleanup_ids
            or self.pending_deployment_cleanup_ids
            or self.cleanup_requested_at is not None
            or not isinstance(failure_code, str)
            or not failure_code
            or self.failure_code != failure_code
        ):
            raise TransitionViolation("Environment does not match the failed build retry.")
        if self.completed_at is None or now < self.completed_at:
            raise DomainError("Environment build cannot be retried before its failure.")
        if now >= self.expires_at:
            raise TransitionViolation("An expired environment must enter cleanup.")
        return replace(
            self,
            status=EnvironmentInstanceStatus.REQUESTED,
            version=self.version + 1,
            completed_at=None,
            failure_code=None,
        )

    def request_cleanup(self, *, now: datetime) -> EnvironmentInstance:
        _aware(now, "cleanup request time")
        if self.status is EnvironmentInstanceStatus.DELETED:
            return self
        if self.status is EnvironmentInstanceStatus.DELETING:
            return self
        if now < self.created_at:
            raise DomainError("Environment cleanup cannot be requested before it was created.")
        no_cleanup_required = not self.resource_ids and not self.deployment_ids
        return replace(
            self,
            status=(
                EnvironmentInstanceStatus.DELETED
                if no_cleanup_required
                else EnvironmentInstanceStatus.DELETING
            ),
            generation=self.generation + 1,
            version=self.version + 1,
            pending_resource_cleanup_ids=frozenset(self.resource_ids),
            pending_deployment_cleanup_ids=frozenset(self.deployment_ids),
            ready_resource_ids=frozenset(),
            ready_deployment_ids=frozenset(),
            completed_at=now if no_cleanup_required else None,
            cleanup_requested_at=now,
            failure_code=None,
        )

    def expire(self, *, now: datetime) -> EnvironmentInstance:
        _aware(now, "expiration observation time")
        if now < self.expires_at:
            raise TransitionViolation("Environment instance has not reached its expiration time.")
        return self.request_cleanup(now=now)

    def confirm_resource_cleanup(
        self,
        *,
        generation: int,
        resource_id: UUID,
        project_id: UUID,
        environment_id: UUID,
        absent: bool,
        now: datetime,
    ) -> EnvironmentInstance:
        self._require_cleanup_observation(generation, project_id, environment_id, now)
        if not isinstance(absent, bool):
            raise DomainError("Environment cleanup requires a confirmed absence observation.")
        if not absent:
            return self
        if resource_id not in self.resource_ids:
            raise DomainError("Resource is not associated with this environment instance.")
        if resource_id not in self.pending_resource_cleanup_ids:
            return self
        return self._record_cleanup(
            pending_resources=self.pending_resource_cleanup_ids - {resource_id}, now=now
        )

    def confirm_deployment_cleanup(
        self,
        *,
        generation: int,
        deployment_id: UUID,
        project_id: UUID,
        environment_id: UUID,
        absent: bool,
        now: datetime,
    ) -> EnvironmentInstance:
        self._require_cleanup_observation(generation, project_id, environment_id, now)
        if not isinstance(absent, bool):
            raise DomainError("Environment cleanup requires a confirmed absence observation.")
        if not absent:
            return self
        if deployment_id not in self.deployment_ids:
            raise DomainError("Deployment is not associated with this environment instance.")
        if deployment_id not in self.pending_deployment_cleanup_ids:
            return self
        return self._record_cleanup(
            pending_deployments=self.pending_deployment_cleanup_ids - {deployment_id}, now=now
        )

    def _record_readiness(
        self,
        *,
        ready_resources: frozenset[UUID] | None = None,
        ready_deployments: frozenset[UUID] | None = None,
    ) -> EnvironmentInstance:
        resources = self.ready_resource_ids if ready_resources is None else ready_resources
        deployments = self.ready_deployment_ids if ready_deployments is None else ready_deployments
        complete = (
            (self.build_id is None or self.build_ready)
            and resources == frozenset(self.resource_ids)
            and deployments == frozenset(self.deployment_ids)
            and (self.deployment_specification is None or bool(self.deployment_ids))
        )
        return replace(
            self,
            ready_resource_ids=resources,
            ready_deployment_ids=deployments,
            status=EnvironmentInstanceStatus.READY if complete else self.status,
            version=self.version + 1,
        )

    def _record_cleanup(
        self,
        *,
        pending_resources: frozenset[UUID] | None = None,
        pending_deployments: frozenset[UUID] | None = None,
        now: datetime,
    ) -> EnvironmentInstance:
        resources = (
            self.pending_resource_cleanup_ids if pending_resources is None else pending_resources
        )
        deployments = (
            self.pending_deployment_cleanup_ids
            if pending_deployments is None
            else pending_deployments
        )
        complete = not resources and not deployments
        return replace(
            self,
            pending_resource_cleanup_ids=resources,
            pending_deployment_cleanup_ids=deployments,
            status=EnvironmentInstanceStatus.DELETED if complete else self.status,
            version=self.version + 1,
            completed_at=now if complete else self.completed_at,
        )

    def _require_ready_observation(
        self,
        generation: int,
        project_id: UUID,
        environment_id: UUID,
        now: datetime,
    ) -> None:
        self._require_generation(generation)
        _aware(now, "readiness observation time")
        if (
            self.status
            not in {
                EnvironmentInstanceStatus.REQUESTED,
                EnvironmentInstanceStatus.BUILDING,
                EnvironmentInstanceStatus.PREPARING,
            }
            or project_id != self.project_id
            or environment_id != self.id
            or now >= self.expires_at
            or now < self.created_at
        ):
            raise TransitionViolation("Environment readiness observation is outside its scope.")

    def _require_cleanup_observation(
        self,
        generation: int,
        project_id: UUID,
        environment_id: UUID,
        now: datetime,
    ) -> None:
        self._require_generation(generation)
        _aware(now, "cleanup observation time")
        if (
            self.status
            not in {
                EnvironmentInstanceStatus.DELETING,
                EnvironmentInstanceStatus.DELETED,
            }
            or project_id != self.project_id
            or environment_id != self.id
            or self.cleanup_requested_at is None
            or now < self.cleanup_requested_at
        ):
            raise TransitionViolation("Environment cleanup observation is outside its scope.")

    def _require_generation(self, generation: int) -> None:
        require_current_generation(
            actual=self.generation, expected=generation, execution="Environment"
        )

    def _validate_lifecycle(self) -> None:
        all_ready = (
            (self.build_id is None or self.build_ready)
            and self.ready_resource_ids == frozenset(self.resource_ids)
            and self.ready_deployment_ids == frozenset(self.deployment_ids)
            and (self.deployment_specification is None or bool(self.deployment_ids))
        )
        if self.status is EnvironmentInstanceStatus.REQUESTED:
            if (
                self.ready_deployment_ids
                or self.pending_resource_cleanup_ids
                or self.pending_deployment_cleanup_ids
                or self.cleanup_requested_at is not None
                or self.completed_at is not None
                or self.failure_code is not None
                or self.build_ready
            ):
                raise DomainError(
                    "A requested environment cannot contain deployment or terminal state."
                )
        elif self.status is EnvironmentInstanceStatus.BUILDING:
            if (
                self.build_id is None
                or self.build_ready
                or self.ready_deployment_ids
                or self.pending_resource_cleanup_ids
                or self.pending_deployment_cleanup_ids
                or self.cleanup_requested_at is not None
                or self.completed_at is not None
                or self.failure_code is not None
            ):
                raise DomainError("A building environment requires its pending source build.")
        elif self.status is EnvironmentInstanceStatus.PREPARING:
            if (
                self.completed_at is not None
                or self.failure_code is not None
                or (self.build_id is not None and not self.build_ready)
                or self.pending_resource_cleanup_ids
                or self.pending_deployment_cleanup_ids
                or self.cleanup_requested_at is not None
                or all_ready
            ):
                raise DomainError("A preparing environment must have outstanding dependencies.")
        elif self.status is EnvironmentInstanceStatus.READY:
            if (
                not all_ready
                or (self.deployment_specification is not None and not self.deployment_ids)
                or self.completed_at is not None
                or self.failure_code is not None
                or self.pending_resource_cleanup_ids
                or self.pending_deployment_cleanup_ids
                or self.cleanup_requested_at is not None
            ):
                raise DomainError("An environment is ready only when every dependency is ready.")
        elif self.status is EnvironmentInstanceStatus.FAILED:
            if (
                self.completed_at is None
                or self.failure_code is None
                or self.pending_resource_cleanup_ids
                or self.pending_deployment_cleanup_ids
                or self.cleanup_requested_at is not None
            ):
                raise DomainError("A failed environment requires a failure and completion time.")
        elif self.status is EnvironmentInstanceStatus.DELETING:
            if (
                self.cleanup_requested_at is None
                or self.completed_at is not None
                or self.failure_code is not None
                or self.ready_resource_ids
                or self.ready_deployment_ids
                or not (self.pending_resource_cleanup_ids or self.pending_deployment_cleanup_ids)
            ):
                raise DomainError("An environment awaiting cleanup requires pending work.")
        elif self.status is EnvironmentInstanceStatus.DELETED:
            if (
                self.pending_resource_cleanup_ids
                or self.pending_deployment_cleanup_ids
                or self.cleanup_requested_at is None
                or self.ready_resource_ids
                or self.ready_deployment_ids
                or self.completed_at is None
                or self.completed_at < self.cleanup_requested_at
                or self.failure_code is not None
            ):
                raise DomainError("An environment is deleted only after all cleanup is confirmed.")
