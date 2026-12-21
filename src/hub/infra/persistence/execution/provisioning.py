"""Fresh, short transaction scopes for each durable worker phase."""

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import and_, delete, exists, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from hub.application.interfaces.provisioning import (
    DatabaseCredentials,
    ExpiredResourceCandidate,
    ProvisioningJob,
    ProvisioningQueue,
    ResourceClaimCandidate,
    ResourceCredentialCipher,
    ResourceDeletionCandidate,
    ResourceOperationCandidate,
    ResourceReconciliationCandidate,
)
from hub.application.messages.environments import PreviewDeploymentRequested
from hub.application.messages.resources import ResourceOperationRequested
from hub.domain.environments.instance import EnvironmentInstance
from hub.domain.resources.operation import OperationAction, ResourceOperation
from hub.domain.resources.resource import Resource as DomainResource
from hub.infra.persistence.environment_mapping import (
    apply_environment_instance_state,
    environment_instance_from_rows,
)
from hub.infra.persistence.models.deployments import EnvironmentInstanceDeploymentRow
from hub.infra.persistence.models.environments import (
    EnvironmentInstanceResourceRow,
    EnvironmentInstanceRow,
)
from hub.infra.persistence.models.project import ProjectEnvironmentRow
from hub.infra.persistence.models.resources import (
    Operation,
    ProviderOrphanRow,
    Reservation,
    Resource,
    ResourceSecret,
)
from hub.infra.persistence.outbox import enqueue_hub_message
from hub.infra.persistence.resource_mapping import (
    apply_resource_operation,
    apply_resource_state,
    operation_row_from_state,
    resource_from_row,
    resource_operation_from_row,
)


async def _database_now(session: AsyncSession) -> datetime:
    now = await session.scalar(select(func.clock_timestamp()))
    assert isinstance(now, datetime)
    return now.astimezone(UTC)


class SqlAlchemyProvisioningQueue(ProvisioningQueue):
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        installation_id: UUID,
        cipher: ResourceCredentialCipher | None,
        key_id: str,
    ) -> None:
        self.sessions = sessions
        self.installation_id = installation_id
        self.cipher = cipher
        self.key_id = key_id

    async def claim_candidate(
        self,
        *,
        operation_id: UUID | None,
        action: OperationAction | None = None,
    ) -> ResourceClaimCandidate | None:
        async with self.sessions() as session, session.begin():
            now = await _database_now(session)
            due = and_(
                Operation.next_attempt_at <= now,
                *(() if operation_id is None else (Operation.id == operation_id,)),
                *(() if action is None else (Operation.action == action,)),
                or_(
                    Operation.status == "pending",
                    and_(Operation.status == "running", Operation.claim_expires_at <= now),
                ),
            )
            resource = await session.scalar(
                select(Resource)
                .where(
                    Resource.installation_id == self.installation_id,
                    exists(select(Operation.id).where(Operation.resource_id == Resource.id, due)),
                )
                .order_by(Resource.created_at)
                .with_for_update(skip_locked=True)
                .limit(1)
            )
            if resource is None:
                return None
            operation = await session.scalar(
                select(Operation)
                .where(Operation.resource_id == resource.id, due)
                .order_by(Operation.created_at, Operation.id)
                .with_for_update(skip_locked=True)
                .limit(1)
            )
            if operation is None:
                return None
            # Candidate selection cannot wait on locked rows. Return a timestamp
            # observed after both locks so the application can evaluate lifecycle
            # eligibility against fresh facts.
            now = await _database_now(session)
            operation_state = resource_operation_from_row(operation)
            state = resource_from_row(resource)
            deletion_row = await session.scalar(
                select(Operation).where(
                    Operation.resource_id == resource.id,
                    Operation.resource_generation == state.deletion_generation,
                    Operation.action == "delete",
                )
            )
            return ResourceClaimCandidate(
                resource=state,
                operation=operation_state,
                deletion_operation=(
                    None if deletion_row is None else resource_operation_from_row(deletion_row)
                ),
                observed_at=now,
            )

    async def get_resource_credentials(self, resource_id: UUID) -> DatabaseCredentials | None:
        async with self.sessions() as session:
            stored = await session.scalar(
                select(ResourceSecret)
                .join(Resource, Resource.id == ResourceSecret.resource_id)
                .where(
                    ResourceSecret.resource_id == resource_id,
                    Resource.installation_id == self.installation_id,
                )
            )
            if stored is None:
                return None
            if self.cipher is None:
                raise RuntimeError("Stored database credentials require a credential cipher")
            return self.cipher.decrypt(resource_id, stored.ciphertext, stored.key_id)

    async def persist_claim(
        self,
        *,
        expected: ResourceClaimCandidate,
        operation: ResourceOperation,
        resource: DomainResource,
        credentials_to_store: DatabaseCredentials | None,
    ) -> bool:
        async with self.sessions() as session, session.begin():
            resource_row = await session.scalar(
                select(Resource)
                .where(
                    Resource.id == expected.resource.id,
                    Resource.installation_id == self.installation_id,
                )
                .with_for_update()
            )
            operation_row = await session.scalar(
                select(Operation).where(Operation.id == expected.operation.id).with_for_update()
            )
            if (
                resource_row is None
                or operation_row is None
                or resource_row.revision != expected.resource.revision
                or resource_operation_from_row(operation_row) != expected.operation
                or operation.status != "running"
                or operation.claim_expires_at is None
            ):
                return False
            now = await _database_now(session)
            if (
                (expected.operation.action != "delete" and now >= expected.operation.deadline_at)
                or operation.id != expected.operation.id
                or operation.resource_id != expected.operation.resource_id
                or operation.resource_generation != expected.operation.resource_generation
                or operation.action != expected.operation.action
                or operation.claim_expires_at <= now
            ):
                return False
            if credentials_to_store is not None:
                if (
                    operation.action != "provision"
                    or self.cipher is None
                    or await session.get(ResourceSecret, resource_row.id) is not None
                ):
                    return False
                session.add(
                    ResourceSecret(
                        resource_id=resource_row.id,
                        key_id=self.key_id,
                        ciphertext=self.cipher.encrypt(resource_row.id, credentials_to_store),
                    )
                )
            apply_resource_operation(operation_row, operation)
            if resource != expected.resource:
                apply_resource_state(resource_row, resource)
            return True

    async def persist_claim_transition(
        self,
        *,
        expected: ResourceClaimCandidate,
        operation: ResourceOperation,
        resource: DomainResource,
        deletion_operation_update: ResourceOperation | None,
        retry_at: datetime | None,
        deletion_enqueue_at: datetime | None,
    ) -> bool:
        async with self.sessions() as session, session.begin():
            resource_row = await session.scalar(
                select(Resource)
                .where(
                    Resource.id == expected.resource.id,
                    Resource.installation_id == self.installation_id,
                )
                .with_for_update()
            )
            operation_row = await session.scalar(
                select(Operation).where(Operation.id == expected.operation.id).with_for_update()
            )
            if (
                resource_row is None
                or operation_row is None
                or resource_row.revision != expected.resource.revision
                or resource_operation_from_row(operation_row) != expected.operation
            ):
                return False
            state = resource_from_row(resource_row)
            deletion_row = await session.scalar(
                select(Operation)
                .where(
                    Operation.resource_id == resource_row.id,
                    Operation.resource_generation == state.deletion_generation,
                    Operation.action == "delete",
                )
                .with_for_update()
            )
            current_deletion = (
                None if deletion_row is None else resource_operation_from_row(deletion_row)
            )
            if current_deletion != expected.deletion_operation:
                return False
            apply_resource_operation(operation_row, operation)
            if resource != expected.resource:
                apply_resource_state(resource_row, resource)
            if deletion_operation_update is not None:
                if deletion_row is None:
                    deletion_row = operation_row_from_state(
                        deletion_operation_update,
                        created_at=deletion_operation_update.next_attempt_at,
                    )
                    session.add(deletion_row)
                else:
                    apply_resource_operation(deletion_row, deletion_operation_update)
                if deletion_enqueue_at is not None:
                    await session.flush()
                    await enqueue_hub_message(
                        session,
                        ResourceOperationRequested(
                            deletion_operation_update.id, deletion_operation_update.attempts
                        ),
                        available_at=deletion_enqueue_at,
                    )
            if retry_at is not None:
                await enqueue_hub_message(
                    session,
                    ResourceOperationRequested(operation.id, operation.attempts),
                    available_at=retry_at,
                )
            return True

    async def recoverable_operation_ids(self, limit: int = 100) -> tuple[tuple[UUID, int], ...]:
        """Return bounded due or lease-expired operations and their attempt count."""
        batch_size = min(max(limit, 1), 500)
        async with self.sessions() as session:
            now = await _database_now(session)
            due = and_(
                Operation.next_attempt_at <= now,
                or_(
                    Operation.status == "pending",
                    and_(Operation.status == "running", Operation.claim_expires_at <= now),
                ),
            )
            rows = await session.execute(
                select(Operation.id, Operation.attempts)
                .join(Resource, Operation.resource_id == Resource.id)
                .where(Resource.installation_id == self.installation_id, due)
                .order_by(Operation.next_attempt_at, Operation.id)
                .limit(batch_size)
            )
            return tuple((operation_id, int(attempts)) for operation_id, attempts in rows)

    async def _locked(
        self, session: AsyncSession, job: ProvisioningJob
    ) -> tuple[Resource | None, Operation | None]:
        resource = await session.scalar(
            select(Resource)
            .where(Resource.id == job.resource_id, Resource.installation_id == self.installation_id)
            .with_for_update()
        )
        operation = await session.scalar(
            select(Operation).where(Operation.id == job.operation_id).with_for_update()
        )
        if (
            resource is None
            or operation is None
            or operation.resource_id != job.resource_id
            or operation.claim_token != job.claim_token
            or operation.status != "running"
        ):
            return None, None
        now = await _database_now(session)
        if operation.claim_expires_at is None or operation.claim_expires_at <= now:
            return None, None
        return resource, operation

    async def persist_ready(
        self,
        *,
        job: ProvisioningJob,
        expected: ResourceOperationCandidate,
        operation: ResourceOperation,
        resource: DomainResource,
        expected_environments: tuple[EnvironmentInstance, ...],
        environments: tuple[EnvironmentInstance, ...],
        preview_handoffs: tuple[tuple[UUID, UUID], ...],
    ) -> bool:
        async with self.sessions() as session, session.begin():
            resource_row, operation_row = await self._locked(session, job)
            if resource_row is None or operation_row is None:
                return False
            if (
                resource_row.revision != expected.resource.revision
                or resource_operation_from_row(operation_row) != expected.operation
            ):
                return False
            now = await _database_now(session)
            environment_rows = tuple(
                await session.scalars(
                    select(EnvironmentInstanceRow)
                    .join(
                        EnvironmentInstanceResourceRow,
                        (
                            EnvironmentInstanceResourceRow.project_id
                            == EnvironmentInstanceRow.project_id
                        )
                        & (
                            EnvironmentInstanceResourceRow.environment_id
                            == EnvironmentInstanceRow.id
                        ),
                    )
                    .where(
                        EnvironmentInstanceResourceRow.project_id == resource.project_id,
                        EnvironmentInstanceResourceRow.resource_id == resource.id,
                    )
                    .order_by(EnvironmentInstanceRow.id)
                    .with_for_update(of=EnvironmentInstanceRow)
                )
            )
            if len(environment_rows) != len(expected_environments):
                return False
            expected_by_id = {environment.id: environment for environment in expected_environments}
            updated_by_id = {environment.id: environment for environment in environments}
            if len(expected_by_id) != len(expected_environments) or len(updated_by_id) != len(
                environments
            ):
                return False
            if not set(updated_by_id).issubset(expected_by_id):
                return False
            staged_environment_updates: list[
                tuple[EnvironmentInstance, EnvironmentInstanceRow, EnvironmentInstanceResourceRow]
            ] = []
            staged_preview_handoffs = tuple(preview_handoffs)
            if len(set(environment_id for environment_id, _ in staged_preview_handoffs)) != len(
                staged_preview_handoffs
            ):
                return False
            for environment_row in environment_rows:
                if resource_row.environment_id != environment_row.definition_id:
                    return False
                resource_associations = tuple(
                    await session.scalars(
                        select(EnvironmentInstanceResourceRow)
                        .where(
                            EnvironmentInstanceResourceRow.project_id == environment_row.project_id,
                            EnvironmentInstanceResourceRow.environment_id == environment_row.id,
                        )
                        .order_by(EnvironmentInstanceResourceRow.resource_id)
                    )
                )
                deployment_associations = tuple(
                    await session.scalars(
                        select(EnvironmentInstanceDeploymentRow)
                        .where(
                            EnvironmentInstanceDeploymentRow.project_id
                            == environment_row.project_id,
                            EnvironmentInstanceDeploymentRow.environment_id == environment_row.id,
                        )
                        .order_by(EnvironmentInstanceDeploymentRow.deployment_id)
                    )
                )
                environment = environment_instance_from_rows(
                    environment_row, resource_associations, deployment_associations
                )
                if expected_by_id.get(environment.id) != environment:
                    return False
                updated_environment = updated_by_id.get(environment.id)
                if updated_environment is None:
                    continue
                if (
                    updated_environment.id != environment.id
                    or updated_environment.project_id != environment.project_id
                    or updated_environment.version != environment.version + 1
                    or updated_environment.generation != environment.generation
                ):
                    return False
                association = next(
                    (item for item in resource_associations if item.resource_id == resource.id),
                    None,
                )
                if association is None:
                    return False
                staged_environment_updates.append(
                    (updated_environment, environment_row, association)
                )

            for environment_id, build_id in staged_preview_handoffs:
                updated_environment = updated_by_id.get(environment_id)
                if (
                    updated_environment is None
                    or updated_environment.project_id != expected.resource.project_id
                    or updated_environment.build_id != build_id
                ):
                    return False

            # Do not dirty ORM state or write outbox rows until every linked
            # aggregate has passed its concurrency and ownership checks. A
            # normal return from this transaction commits, so returning False
            # after an earlier mutation would otherwise persist a partial phase.
            apply_resource_state(resource_row, resource)
            apply_resource_operation(operation_row, operation)
            for updated_environment, environment_row, association in staged_environment_updates:
                apply_environment_instance_state(updated_environment, environment_row)
                association.ready = resource.id in updated_environment.ready_resource_ids
            for environment_id, build_id in staged_preview_handoffs:
                await enqueue_hub_message(
                    session,
                    PreviewDeploymentRequested(
                        expected.resource.project_id, environment_id, build_id
                    ),
                    available_at=now,
                )
            return True

    async def deletion_candidate(self, job: ProvisioningJob) -> ResourceDeletionCandidate | None:
        async with self.sessions() as session, session.begin():
            resource, operation = await self._locked(session, job)
            if resource is None:
                return None
            assert operation is not None
            now = await _database_now(session)
            provisioning = tuple(
                await session.scalars(
                    select(Operation)
                    .where(
                        Operation.resource_id == resource.id,
                        Operation.action == "provision",
                    )
                    .order_by(Operation.id)
                )
            )
            environment_rows = tuple(
                await session.scalars(
                    select(EnvironmentInstanceRow)
                    .join(
                        EnvironmentInstanceResourceRow,
                        (
                            EnvironmentInstanceResourceRow.project_id
                            == EnvironmentInstanceRow.project_id
                        )
                        & (
                            EnvironmentInstanceResourceRow.environment_id
                            == EnvironmentInstanceRow.id
                        ),
                    )
                    .where(
                        EnvironmentInstanceResourceRow.project_id == resource.project_id,
                        EnvironmentInstanceResourceRow.resource_id == resource.id,
                    )
                    .order_by(EnvironmentInstanceRow.id)
                    .with_for_update(of=EnvironmentInstanceRow)
                )
            )
            environment_states = []
            for row in environment_rows:
                resources = tuple(
                    await session.scalars(
                        select(EnvironmentInstanceResourceRow).where(
                            EnvironmentInstanceResourceRow.project_id == row.project_id,
                            EnvironmentInstanceResourceRow.environment_id == row.id,
                        )
                    )
                )
                deployments = tuple(
                    await session.scalars(
                        select(EnvironmentInstanceDeploymentRow).where(
                            EnvironmentInstanceDeploymentRow.project_id == row.project_id,
                            EnvironmentInstanceDeploymentRow.environment_id == row.id,
                        )
                    )
                )
                environment_states.append(
                    environment_instance_from_rows(row, resources, deployments)
                )
            environments = tuple(environment_states)
            return ResourceDeletionCandidate(
                resource=resource_from_row(resource),
                operation=resource_operation_from_row(operation),
                provisioning_operations=tuple(
                    resource_operation_from_row(row) for row in provisioning
                ),
                observed_at=now,
                environments=environments,
            )

    async def persist_deletion(
        self,
        *,
        job: ProvisioningJob,
        expected: ResourceDeletionCandidate,
        operation: ResourceOperation,
        resource: DomainResource,
        cancelled_operations: tuple[ResourceOperation, ...],
        retry_at: datetime | None,
        release_reservation: bool,
        delete_resource_credentials: bool,
        environments: tuple[EnvironmentInstance, ...] = (),
    ) -> bool:
        async with self.sessions() as session, session.begin():
            resource_row, operation_row = await self._locked(session, job)
            if resource_row is None or operation_row is None:
                return False
            if (
                resource_row.revision != expected.resource.revision
                or resource_operation_from_row(operation_row) != expected.operation
            ):
                return False
            provisioning_rows = tuple(
                await session.scalars(
                    select(Operation)
                    .where(
                        Operation.resource_id == resource_row.id,
                        Operation.action == "provision",
                    )
                    .order_by(Operation.id)
                    .with_for_update()
                )
            )
            current_provisioning = tuple(
                resource_operation_from_row(row) for row in provisioning_rows
            )
            if current_provisioning != expected.provisioning_operations:
                return False

            expected_environments = {item.id: item for item in expected.environments}
            environment_rows: dict[UUID, EnvironmentInstanceRow] = {}
            environment_association_rows: dict[UUID, EnvironmentInstanceResourceRow] = {}
            for updated_environment in environments:
                expected_environment = expected_environments.get(updated_environment.id)
                if expected_environment is None:
                    return False
                environment_row = await session.scalar(
                    select(EnvironmentInstanceRow)
                    .where(
                        EnvironmentInstanceRow.project_id == updated_environment.project_id,
                        EnvironmentInstanceRow.id == updated_environment.id,
                    )
                    .with_for_update()
                )
                if environment_row is None:
                    return False
                resource_associations = tuple(
                    await session.scalars(
                        select(EnvironmentInstanceResourceRow).where(
                            EnvironmentInstanceResourceRow.project_id == environment_row.project_id,
                            EnvironmentInstanceResourceRow.environment_id == environment_row.id,
                        )
                    )
                )
                deployment_associations = tuple(
                    await session.scalars(
                        select(EnvironmentInstanceDeploymentRow).where(
                            EnvironmentInstanceDeploymentRow.project_id
                            == environment_row.project_id,
                            EnvironmentInstanceDeploymentRow.environment_id == environment_row.id,
                        )
                    )
                )
                current_environment = environment_instance_from_rows(
                    environment_row, resource_associations, deployment_associations
                )
                if (
                    current_environment != expected_environment
                    or resource_row.environment_id != current_environment.definition_id
                    or updated_environment.version != current_environment.version + 1
                    or resource.id not in updated_environment.resource_ids
                    or resource.id in updated_environment.pending_resource_cleanup_ids
                ):
                    return False
                association = await session.scalar(
                    select(EnvironmentInstanceResourceRow)
                    .where(
                        EnvironmentInstanceResourceRow.project_id == updated_environment.project_id,
                        EnvironmentInstanceResourceRow.environment_id == updated_environment.id,
                        EnvironmentInstanceResourceRow.resource_id == resource.id,
                    )
                    .with_for_update()
                )
                if association is None:
                    return False
                environment_rows[updated_environment.id] = environment_row
                environment_association_rows[updated_environment.id] = association

            apply_resource_operation(operation_row, operation)
            apply_resource_state(resource_row, resource)
            updates = {item.id: item for item in cancelled_operations}
            for row, current in zip(provisioning_rows, current_provisioning, strict=True):
                updated = updates.get(current.id)
                if updated is not None:
                    apply_resource_operation(row, updated)
            for updated_environment in environments:
                environment_row = environment_rows[updated_environment.id]
                apply_environment_instance_state(updated_environment, environment_row)
                association = environment_association_rows[updated_environment.id]
                association.ready = resource.id in updated_environment.ready_resource_ids
                association.cleanup_pending = (
                    resource.id in updated_environment.pending_resource_cleanup_ids
                )
            if retry_at is not None:
                await enqueue_hub_message(
                    session,
                    ResourceOperationRequested(operation.id, operation.attempts),
                    available_at=retry_at,
                )
            if release_reservation:
                reservation = await session.get(Reservation, resource_row.id)
                if reservation is not None and reservation.released_at is None:
                    reservation.released_at = expected.observed_at
            if delete_resource_credentials:
                await session.execute(
                    delete(ResourceSecret).where(ResourceSecret.resource_id == resource_row.id)
                )
            return True

    async def operation_candidate(self, job: ProvisioningJob) -> ResourceOperationCandidate | None:
        async with self.sessions() as session, session.begin():
            resource, operation = await self._locked(session, job)
            if resource is None:
                return None
            assert operation is not None
            now = await _database_now(session)
            state = resource_from_row(resource)
            deletion = await session.scalar(
                select(Operation).where(
                    Operation.resource_id == resource.id,
                    Operation.resource_generation == state.deletion_generation,
                    Operation.action == "delete",
                )
            )
            return ResourceOperationCandidate(
                resource=state,
                operation=resource_operation_from_row(operation),
                deletion_operation=(
                    None if deletion is None else resource_operation_from_row(deletion)
                ),
                observed_at=now,
            )

    async def persist_heartbeat(
        self,
        *,
        job: ProvisioningJob,
        expected: ResourceOperationCandidate,
        operation: ResourceOperation,
    ) -> bool:
        async with self.sessions() as session, session.begin():
            resource_row, operation_row = await self._locked(session, job)
            if (
                resource_row is None
                or operation_row is None
                or resource_row.revision != expected.resource.revision
                or resource_operation_from_row(operation_row) != expected.operation
                or operation.id != job.operation_id
                or operation.resource_id != job.resource_id
                or operation.resource_generation != job.generation
                or operation.claim_token != job.claim_token
                or operation.status != "running"
                or operation.claim_expires_at is None
            ):
                return False
            now = await _database_now(session)
            if operation.claim_expires_at <= now:
                return False
            apply_resource_operation(operation_row, operation)
            return True

    async def environment_readiness_candidates(
        self, resource: DomainResource
    ) -> tuple[EnvironmentInstance, ...]:
        async with self.sessions() as session:
            environment_rows = tuple(
                await session.scalars(
                    select(EnvironmentInstanceRow)
                    .join(
                        EnvironmentInstanceResourceRow,
                        (
                            EnvironmentInstanceResourceRow.project_id
                            == EnvironmentInstanceRow.project_id
                        )
                        & (
                            EnvironmentInstanceResourceRow.environment_id
                            == EnvironmentInstanceRow.id
                        ),
                    )
                    .where(
                        EnvironmentInstanceResourceRow.project_id == resource.project_id,
                        EnvironmentInstanceResourceRow.resource_id == resource.id,
                    )
                    .order_by(EnvironmentInstanceRow.id)
                )
            )
            candidates = []
            for environment_row in environment_rows:
                resource_associations = tuple(
                    await session.scalars(
                        select(EnvironmentInstanceResourceRow)
                        .where(
                            EnvironmentInstanceResourceRow.project_id == environment_row.project_id,
                            EnvironmentInstanceResourceRow.environment_id == environment_row.id,
                        )
                        .order_by(EnvironmentInstanceResourceRow.resource_id)
                    )
                )
                deployment_associations = tuple(
                    await session.scalars(
                        select(EnvironmentInstanceDeploymentRow)
                        .where(
                            EnvironmentInstanceDeploymentRow.project_id
                            == environment_row.project_id,
                            EnvironmentInstanceDeploymentRow.environment_id == environment_row.id,
                        )
                        .order_by(EnvironmentInstanceDeploymentRow.deployment_id)
                    )
                )
                candidates.append(
                    environment_instance_from_rows(
                        environment_row, resource_associations, deployment_associations
                    )
                )
            return tuple(candidates)

    async def persist_failure(
        self,
        *,
        job: ProvisioningJob,
        expected: ResourceOperationCandidate,
        operation: ResourceOperation,
        resource: DomainResource,
        deletion_operation_update: ResourceOperation | None,
        retry_at: datetime | None,
        deletion_enqueue_at: datetime | None,
    ) -> bool:
        async with self.sessions() as session, session.begin():
            resource_row, operation_row = await self._locked(session, job)
            if resource_row is None or operation_row is None:
                return False
            if (
                resource_row.revision != expected.resource.revision
                or resource_operation_from_row(operation_row) != expected.operation
            ):
                return False
            current_resource = resource_from_row(resource_row)
            deletion_row = await session.scalar(
                select(Operation)
                .where(
                    Operation.resource_id == resource_row.id,
                    Operation.resource_generation == current_resource.deletion_generation,
                    Operation.action == "delete",
                )
                .with_for_update()
            )
            current_deletion = (
                None if deletion_row is None else resource_operation_from_row(deletion_row)
            )
            if current_deletion != expected.deletion_operation:
                return False

            apply_resource_operation(operation_row, operation)
            if resource != expected.resource:
                apply_resource_state(resource_row, resource)
            if retry_at is not None:
                await enqueue_hub_message(
                    session,
                    ResourceOperationRequested(operation.id, operation.attempts),
                    available_at=retry_at,
                )
            if deletion_operation_update is not None:
                if deletion_row is None:
                    deletion_row = operation_row_from_state(
                        deletion_operation_update,
                        created_at=deletion_operation_update.next_attempt_at,
                    )
                    session.add(deletion_row)
                else:
                    apply_resource_operation(deletion_row, deletion_operation_update)
                if deletion_enqueue_at is not None:
                    await session.flush()
                    await enqueue_hub_message(
                        session,
                        ResourceOperationRequested(
                            deletion_operation_update.id, deletion_operation_update.attempts
                        ),
                        available_at=deletion_enqueue_at,
                    )
            return True

    async def persist_cancellation(
        self,
        *,
        job: ProvisioningJob,
        expected: ResourceOperationCandidate,
        operation: ResourceOperation,
        resource: DomainResource,
        deletion_operation_update: ResourceOperation,
        enqueue_at: datetime | None,
    ) -> bool:
        async with self.sessions() as session, session.begin():
            resource_row, operation_row = await self._locked(session, job)
            if resource_row is None or operation_row is None:
                return False
            if (
                resource_row.revision != expected.resource.revision
                or resource_operation_from_row(operation_row) != expected.operation
            ):
                return False
            current_resource = resource_from_row(resource_row)
            deletion_row = await session.scalar(
                select(Operation)
                .where(
                    Operation.resource_id == resource_row.id,
                    Operation.resource_generation == current_resource.deletion_generation,
                    Operation.action == "delete",
                )
                .with_for_update()
            )
            current_deletion = (
                None if deletion_row is None else resource_operation_from_row(deletion_row)
            )
            if current_deletion != expected.deletion_operation:
                return False
            apply_resource_operation(operation_row, operation)
            if resource != expected.resource:
                apply_resource_state(resource_row, resource)
            if deletion_row is None:
                deletion_row = operation_row_from_state(
                    deletion_operation_update,
                    created_at=deletion_operation_update.next_attempt_at,
                )
                session.add(deletion_row)
            else:
                apply_resource_operation(deletion_row, deletion_operation_update)
            if enqueue_at is not None:
                await session.flush()
                await enqueue_hub_message(
                    session,
                    ResourceOperationRequested(
                        deletion_operation_update.id, deletion_operation_update.attempts
                    ),
                    available_at=enqueue_at,
                )
            return True

    async def find_expired_resources(self) -> tuple[ExpiredResourceCandidate, ...]:
        async with self.sessions() as session, session.begin():
            candidate_time = await _database_now(session)
            resources = list(
                await session.scalars(
                    select(Resource)
                    .where(
                        Resource.installation_id == self.installation_id,
                        Resource.desired_state == "running",
                        Resource.expires_at <= candidate_time,
                        or_(
                            Resource.environment_id.is_(None),
                            exists(
                                select(1)
                                .select_from(ProjectEnvironmentRow)
                                .where(
                                    ProjectEnvironmentRow.id == Resource.environment_id,
                                    ProjectEnvironmentRow.project_id == Resource.project_id,
                                    ProjectEnvironmentRow.lifetime == "ephemeral",
                                )
                            ),
                        ),
                    )
                    .with_for_update(skip_locked=True)
                    .limit(100)
                )
            )
            now = await _database_now(session)
            candidates = []
            for resource in resources:
                state = resource_from_row(resource)
                operation_row = await session.scalar(
                    select(Operation).where(
                        Operation.resource_id == resource.id,
                        Operation.resource_generation == state.deletion_generation,
                        Operation.action == "delete",
                    )
                )
                candidates.append(
                    ExpiredResourceCandidate(
                        resource=state,
                        deletion_operation=(
                            None
                            if operation_row is None
                            else resource_operation_from_row(operation_row)
                        ),
                        observed_at=now,
                    )
                )
            return tuple(candidates)

    async def schedule_deletion(
        self,
        *,
        expected_revision: int,
        expected_operation: ResourceOperation | None,
        resource: DomainResource,
        operation: ResourceOperation,
        enqueue: bool,
    ) -> bool:
        async with self.sessions() as session, session.begin():
            resource_row = await session.scalar(
                select(Resource)
                .where(
                    Resource.id == resource.id,
                    Resource.installation_id == self.installation_id,
                )
                .with_for_update()
            )
            if resource_row is None or resource_row.revision != expected_revision:
                return False
            current_operation = await session.scalar(
                select(Operation)
                .where(
                    Operation.resource_id == resource_row.id,
                    Operation.resource_generation == operation.resource_generation,
                    Operation.action == "delete",
                )
                .with_for_update()
            )
            persisted_operation = (
                None
                if current_operation is None
                else resource_operation_from_row(current_operation)
            )
            if persisted_operation != expected_operation:
                return False

            apply_resource_state(resource_row, resource)
            if current_operation is None:
                current_operation = operation_row_from_state(
                    operation, created_at=operation.next_attempt_at
                )
                session.add(current_operation)
            else:
                apply_resource_operation(current_operation, operation)
            if enqueue:
                await session.flush()
                await enqueue_hub_message(
                    session,
                    ResourceOperationRequested(operation.id, operation.attempts),
                    available_at=operation.next_attempt_at,
                )
            return True

    async def reconciliation_candidates(
        self, *, target_id: str, resource_ids: tuple[UUID, ...]
    ) -> tuple[ResourceReconciliationCandidate, ...]:
        async with self.sessions() as session:
            resources = tuple(
                await session.scalars(
                    select(Resource)
                    .where(
                        Resource.installation_id == self.installation_id,
                        Resource.target_id == target_id,
                    )
                    .order_by(Resource.id)
                )
            )
            now = await _database_now(session)
            provider_ids = set(resource_ids)
            resource_states = {row.id: resource_from_row(row) for row in resources}
            operation_rows = tuple(
                await session.scalars(
                    select(Operation).where(
                        Operation.resource_id.in_(tuple(resource_states)),
                        Operation.action.in_(("delete", "reconcile")),
                    )
                )
            )
            deletion_by_resource: dict[UUID, ResourceOperation] = {}
            reconciliation_by_resource: dict[UUID, ResourceOperation] = {}
            for operation_row in operation_rows:
                operation = resource_operation_from_row(operation_row)
                state = resource_states[operation.resource_id]
                if (
                    operation.action == "delete"
                    and operation.resource_generation == state.deletion_generation
                ):
                    deletion_by_resource[operation.resource_id] = operation
                elif (
                    operation.action == "reconcile"
                    and operation.resource_generation == state.generation
                ):
                    reconciliation_by_resource[operation.resource_id] = operation
            candidates = []
            for row in resources:
                state = resource_states[row.id]
                candidates.append(
                    ResourceReconciliationCandidate(
                        resource=state,
                        provider_present=row.id in provider_ids,
                        deletion_operation=deletion_by_resource.get(row.id),
                        reconciliation_operation=reconciliation_by_resource.get(row.id),
                        observed_at=now,
                    )
                )
            return tuple(candidates)

    async def record_provider_orphans(self, resource_ids: tuple[UUID, ...]) -> None:
        async with self.sessions() as session, session.begin():
            now = await _database_now(session)
            known_ids = set(
                await session.scalars(
                    select(Resource.id).where(Resource.installation_id == self.installation_id)
                )
            )
            for resource_id in set(resource_ids) - known_ids:
                orphan = await session.get(ProviderOrphanRow, resource_id, with_for_update=True)
                if orphan is None:
                    session.add(
                        ProviderOrphanRow(
                            resource_id=resource_id,
                            installation_id=self.installation_id,
                            last_seen_at=now,
                        )
                    )
                else:
                    orphan.last_seen_at = now

    async def persist_reconciliation(
        self,
        *,
        expected: ResourceReconciliationCandidate,
        resource: DomainResource,
        deletion_operation_update: ResourceOperation | None,
        deletion_enqueue: bool,
        reconciliation_operation_update: ResourceOperation | None,
        reconciliation_enqueue: bool,
    ) -> bool:
        async with self.sessions() as session, session.begin():
            resource_row = await session.scalar(
                select(Resource)
                .where(
                    Resource.id == expected.resource.id,
                    Resource.installation_id == self.installation_id,
                )
                .with_for_update(skip_locked=True)
            )
            if resource_row is None or resource_row.revision != expected.resource.revision:
                return False
            deletion_row = await session.scalar(
                select(Operation)
                .where(
                    Operation.resource_id == resource_row.id,
                    Operation.resource_generation == expected.resource.deletion_generation,
                    Operation.action == "delete",
                )
                .with_for_update()
            )
            reconciliation_row = await session.scalar(
                select(Operation)
                .where(
                    Operation.resource_id == resource_row.id,
                    Operation.resource_generation == expected.resource.generation,
                    Operation.action == "reconcile",
                )
                .with_for_update()
            )
            current_deletion = (
                None if deletion_row is None else resource_operation_from_row(deletion_row)
            )
            current_reconciliation = (
                None
                if reconciliation_row is None
                else resource_operation_from_row(reconciliation_row)
            )
            if (
                current_deletion != expected.deletion_operation
                or current_reconciliation != expected.reconciliation_operation
            ):
                return False
            if resource != expected.resource:
                apply_resource_state(resource_row, resource)
            for row, update, enqueue in (
                (deletion_row, deletion_operation_update, deletion_enqueue),
                (
                    reconciliation_row,
                    reconciliation_operation_update,
                    reconciliation_enqueue,
                ),
            ):
                if update is None:
                    continue
                if row is not None and row.id != update.id:
                    row = None
                if row is None:
                    row = operation_row_from_state(update, created_at=expected.observed_at)
                    session.add(row)
                else:
                    apply_resource_operation(row, update)
                if enqueue:
                    await session.flush()
                    await enqueue_hub_message(
                        session,
                        ResourceOperationRequested(update.id, update.attempts),
                        available_at=update.next_attempt_at,
                    )
            return True
