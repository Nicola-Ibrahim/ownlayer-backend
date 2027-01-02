"""Read the trusted business facts needed by Hub's OPA policies."""

from dataclasses import replace
from typing import Any, Literal, cast
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend_core.authorization.contracts import AuthorizationRequest
from backend_core.mediator.messages import Command, Query
from hub.application.interfaces.authorization import AuthorizationRepository
from hub.authorization import authorization_facts
from hub.infra.persistence.delivery.application_deployment_models import ApplicationDeploymentRow
from hub.infra.persistence.delivery.image_build_models import ImageBuildRow
from hub.infra.persistence.environments.models import EnvironmentInstanceRow
from hub.infra.persistence.infrastructure.models import (
    AwsCustomerConnectionRow,
    CustomerVpsRow,
    TerraformRunRow,
    TerraformStackRow,
)
from hub.infra.persistence.organizations.models import (
    OrganizationInvitationRow,
    OrganizationMembershipRow,
    OrganizationRow,
)
from hub.infra.persistence.projects.models import ProjectMembershipRow, ProjectRow
from hub.infra.persistence.resources.models import ResourceOperationRow, ResourceRow
from hub.infra.persistence.services.models import ServiceRow
from hub.infra.persistence.source_control.models import (
    RepositoryAccessRow,
    RepositoryRow,
    SourceControlConnectionRow,
)
from hub.infra.persistence.source_control.operation_models import (
    PrivateRepositoryCreationRow,
    SourceImportRow,
)
from hub.infra.persistence.source_control.preparation_models import SourcePreparationRow
from identity.application.users.account_facts import GetActiveUserIdsQuery
from identity.infra.facade import IdentityFacade

type ProjectRole = Literal["developer", "admin"]


class SQLAlchemyAuthorizationRepository(AuthorizationRepository):
    """Resolve only the locked ownership and membership facts used by one OPA request."""

    def __init__(self, session: AsyncSession, identity: IdentityFacade) -> None:
        self._session = session
        self._identity = identity

    async def read(
        self, *, subject_id: UUID, operation: Command[Any] | Query[Any]
    ) -> AuthorizationRequest:
        requested_project = getattr(operation, "project_id", None)
        actual_project = await self._target_project_id(operation) or requested_project
        organization_id, invited_user_id = await self._invitation_facts(operation)
        if actual_project is not None:
            organization_id = await self._project_organization_id(actual_project)

        role = (
            await self._project_role(subject_id, actual_project, operation)
            if actual_project is not None
            else None
        )
        facts = replace(
            authorization_facts(
                operation,
                actor_id=subject_id,
                project_id=actual_project,
                role=role,
            ),
            requested_project_id=requested_project,
        )

        if self._uuid_attr(operation, "invitation_id") is not None:
            facts = replace(facts, target_exists=invited_user_id is not None)
        facts = await self._organization_facts(
            operation,
            facts,
            organization_id=organization_id,
            invited_user_id=invited_user_id,
        )
        facts = await self._organization_resource_facts(operation, facts, organization_id)
        if actual_project is not None:
            facts = await self._project_resource_facts(
                operation, facts, subject_id=subject_id, project_id=actual_project
            )
        return facts

    async def _target_project_id(self, operation: object) -> UUID | None:
        operation_id = self._uuid_attr(operation, "operation_id")
        if operation_id is not None:
            return cast(
                UUID | None,
                await self._session.scalar(
                    select(ResourceRow.project_id)
                    .join(ResourceOperationRow, ResourceRow.id == ResourceOperationRow.resource_id)
                    .where(ResourceOperationRow.id == operation_id)
                ),
            )
        resource_id = self._uuid_attr(operation, "resource_id")
        if resource_id is not None:
            return cast(
                UUID | None,
                await self._session.scalar(
                    select(ResourceRow.project_id).where(ResourceRow.id == resource_id)
                ),
            )
        repository_id = self._uuid_attr(operation, "repository_id") or self._uuid_attr(
            operation, "source_repository_id"
        )
        if repository_id is not None:
            return cast(
                UUID | None,
                await self._session.scalar(
                    select(RepositoryRow.project_id).where(RepositoryRow.id == repository_id)
                ),
            )
        service_id = self._uuid_attr(operation, "service_id")
        if service_id is not None:
            statement = select(ServiceRow.project_id).where(ServiceRow.id == service_id)
            requested_project = self._uuid_attr(operation, "project_id")
            if requested_project is not None:
                statement = statement.where(ServiceRow.project_id == requested_project)
            return cast(UUID | None, await self._session.scalar(statement))
        connector_id = self._uuid_attr(operation, "connector_id")
        if connector_id is not None:
            return cast(
                UUID | None,
                await self._session.scalar(
                    select(SourceControlConnectionRow.project_id).where(
                        SourceControlConnectionRow.id == connector_id
                    )
                ),
            )
        creation_id = self._uuid_attr(operation, "creation_id")
        if creation_id is not None:
            return cast(
                UUID | None,
                await self._session.scalar(
                    select(PrivateRepositoryCreationRow.project_id).where(
                        PrivateRepositoryCreationRow.id == creation_id
                    )
                ),
            )
        import_id = self._uuid_attr(operation, "import_id")
        if import_id is not None:
            return cast(
                UUID | None,
                await self._session.scalar(
                    select(SourceImportRow.project_id).where(SourceImportRow.id == import_id)
                ),
            )
        deployment_id = self._uuid_attr(operation, "deployment_id")
        if deployment_id is not None:
            return cast(
                UUID | None,
                await self._session.scalar(
                    select(ApplicationDeploymentRow.project_id)
                    .where(ApplicationDeploymentRow.id == deployment_id)
                    .with_for_update(read=True)
                ),
            )
        build_id = self._uuid_attr(operation, "build_id")
        if build_id is not None:
            return cast(
                UUID | None,
                await self._session.scalar(
                    select(ImageBuildRow.project_id).where(ImageBuildRow.id == build_id)
                ),
            )
        instance_id = self._uuid_attr(operation, "instance_id")
        if instance_id is not None:
            return cast(
                UUID | None,
                await self._session.scalar(
                    select(EnvironmentInstanceRow.project_id)
                    .where(EnvironmentInstanceRow.id == instance_id)
                    .with_for_update(read=True)
                ),
            )
        preparation_id = self._uuid_attr(operation, "preparation_id")
        if preparation_id is not None:
            return cast(
                UUID | None,
                await self._session.scalar(
                    select(SourcePreparationRow.project_id).where(
                        SourcePreparationRow.id == preparation_id
                    )
                ),
            )
        return None

    async def _invitation_facts(self, operation: object) -> tuple[UUID | None, UUID | None]:
        organization_id = self._uuid_attr(operation, "organization_id")
        invitation_id = self._uuid_attr(operation, "invitation_id")
        if invitation_id is None:
            return organization_id, None
        invitation = await self._session.execute(
            select(OrganizationInvitationRow.organization_id, OrganizationInvitationRow.user_id)
            .where(OrganizationInvitationRow.id == invitation_id)
            .with_for_update(read=True)
        )
        row = invitation.one_or_none()
        return (organization_id, None) if row is None else (row.organization_id, row.user_id)

    async def _project_organization_id(self, project_id: UUID) -> UUID | None:
        return cast(
            UUID | None,
            await self._session.scalar(
                select(ProjectRow.organization_id).where(ProjectRow.id == project_id)
            ),
        )

    async def _project_role(
        self, user_id: UUID, project_id: UUID, operation: object
    ) -> ProjectRole | None:
        # Lock project rows before reading account state; membership mutations use this order too.
        locked_project = await self._session.scalar(
            select(ProjectRow.id)
            .where(ProjectRow.id == project_id)
            .with_for_update(read=self._uuid_attr(operation, "user_id") is None)
        )
        if locked_project is None:
            return None
        result = await self._identity.query(GetActiveUserIdsQuery(user_ids=(user_id,)))
        if result.is_fail:
            raise result.failure.error
        active_users = frozenset(result.value.user_ids)
        if user_id not in active_users:
            return None
        role = await self._session.scalar(
            select(ProjectMembershipRow.role)
            .join(ProjectRow, ProjectRow.id == ProjectMembershipRow.project_id)
            .join(
                OrganizationMembershipRow,
                (OrganizationMembershipRow.organization_id == ProjectRow.organization_id)
                & (OrganizationMembershipRow.user_id == ProjectMembershipRow.user_id),
            )
            .where(
                ProjectMembershipRow.user_id == user_id,
                ProjectMembershipRow.project_id == project_id,
                OrganizationMembershipRow.active.is_(True),
                OrganizationMembershipRow.organization_id.in_(
                    select(OrganizationRow.id).where(OrganizationRow.active.is_(True))
                ),
            )
            .with_for_update(read=True)
        )
        return cast(ProjectRole, role) if role in {"developer", "admin"} else None

    async def _organization_facts(
        self,
        operation: object,
        facts: AuthorizationRequest,
        *,
        organization_id: UUID | None,
        invited_user_id: UUID | None,
    ) -> AuthorizationRequest:
        if organization_id is None:
            return facts
        organization_exists = await self._active_organization_id(organization_id)
        organization_role = await self._organization_role(organization_id, facts.subject_id)
        updated = replace(
            facts,
            organization_id=organization_id if organization_exists is not None else None,
            organization_role=organization_role,
            invited_user_id=invited_user_id,
            target_exists=(
                facts.target_exists
                if facts.target_exists is not None
                else organization_exists is not None
            ),
        )
        if self._uuid_attr(operation, "invitation_id") is not None and organization_exists is None:
            updated = replace(updated, target_exists=False)
        new_owner_id = self._uuid_attr(operation, "new_owner_user_id")
        if new_owner_id is None:
            return updated
        target_member = await self._session.scalar(
            select(OrganizationMembershipRow.user_id).where(
                OrganizationMembershipRow.organization_id == organization_id,
                OrganizationMembershipRow.user_id == new_owner_id,
                OrganizationMembershipRow.active.is_(True),
            )
        )
        result = await self._identity.query(GetActiveUserIdsQuery(user_ids=(new_owner_id,)))
        if result.is_fail:
            raise result.failure.error
        active_users = frozenset(result.value.user_ids)
        return replace(
            updated,
            target_exists=(
                organization_exists is not None
                and target_member == new_owner_id
                and new_owner_id in active_users
            ),
        )

    async def _active_organization_id(self, organization_id: UUID) -> UUID | None:
        return cast(
            UUID | None,
            await self._session.scalar(
                select(OrganizationRow.id).where(
                    OrganizationRow.id == organization_id,
                    OrganizationRow.active.is_(True),
                )
            ),
        )

    async def _organization_role(self, organization_id: UUID, user_id: UUID) -> str | None:
        return cast(
            str | None,
            await self._session.scalar(
                select(OrganizationMembershipRow.role).where(
                    OrganizationMembershipRow.organization_id == organization_id,
                    OrganizationMembershipRow.user_id == user_id,
                    OrganizationMembershipRow.active.is_(True),
                    OrganizationMembershipRow.organization_id.in_(
                        select(OrganizationRow.id).where(OrganizationRow.active.is_(True))
                    ),
                )
            ),
        )

    async def _organization_resource_facts(
        self,
        operation: object,
        facts: AuthorizationRequest,
        organization_id: UUID | None,
    ) -> AuthorizationRequest:
        if organization_id is None:
            return facts
        server_id = self._uuid_attr(operation, "server_id")
        if server_id is not None:
            exists = await self._session.scalar(
                select(CustomerVpsRow.id)
                .where(
                    CustomerVpsRow.id == server_id,
                    CustomerVpsRow.organization_id == organization_id,
                )
                .with_for_update(read=True)
            )
            return replace(facts, target_exists=exists is not None)
        connection_id = self._uuid_attr(operation, "connection_id")
        if connection_id is not None:
            exists = await self._session.scalar(
                select(AwsCustomerConnectionRow.id)
                .where(
                    AwsCustomerConnectionRow.id == connection_id,
                    AwsCustomerConnectionRow.organization_id == organization_id,
                )
                .with_for_update(read=True)
            )
            return replace(facts, target_exists=exists is not None)
        stack_id = self._uuid_attr(operation, "stack_id")
        updated = facts
        if stack_id is not None:
            exists = await self._session.scalar(
                select(TerraformStackRow.id)
                .where(
                    TerraformStackRow.id == stack_id,
                    TerraformStackRow.organization_id == organization_id,
                )
                .with_for_update(read=True)
            )
            updated = replace(updated, target_exists=exists is not None)
        run_id = self._uuid_attr(operation, "run_id")
        if run_id is not None:
            statement = select(TerraformRunRow.id).where(
                TerraformRunRow.id == run_id,
                TerraformRunRow.organization_id == organization_id,
            )
            if stack_id is not None:
                statement = statement.where(TerraformRunRow.stack_id == stack_id)
            exists = await self._session.scalar(statement.with_for_update(read=True))
            updated = replace(updated, target_exists=exists is not None)
        return updated

    async def _project_resource_facts(
        self,
        operation: object,
        facts: AuthorizationRequest,
        *,
        subject_id: UUID,
        project_id: UUID,
    ) -> AuthorizationRequest:
        facts = await self._owned_project_resource_facts(operation, facts, project_id)
        connector_id = self._uuid_attr(operation, "connector_id")
        if connector_id is not None:
            exists = await self._session.scalar(
                select(SourceControlConnectionRow.id)
                .where(
                    SourceControlConnectionRow.id == connector_id,
                    SourceControlConnectionRow.project_id == project_id,
                )
                .with_for_update(read=True)
            )
            facts = replace(facts, target_exists=exists is not None)

        repository_id = self._uuid_attr(operation, "repository_id") or self._uuid_attr(
            operation, "source_repository_id"
        )
        preparation_id = self._uuid_attr(operation, "preparation_id")
        if preparation_id is not None:
            repository_id = await self._repository_for_preparation(project_id, preparation_id)
        service_id = self._uuid_attr(operation, "service_id")
        service_exists: bool | None = None
        if service_id is not None:
            repository_id, service_exists = await self._service_repository(project_id, service_id)
        deployment_id = self._uuid_attr(operation, "deployment_id")
        if deployment_id is not None:
            repository_id = await self._repository_for_deployment(project_id, deployment_id)
        build_id = self._uuid_attr(operation, "build_id")
        if build_id is not None:
            repository_id = await self._repository_for_build(project_id, build_id)
        if repository_id is not None:
            repository_exists, role = await self._repository_access(
                project_id, repository_id, subject_id
            )
            facts = replace(facts, repository_role=role, target_exists=repository_exists)
        if service_exists is not None:
            facts = replace(facts, target_exists=service_exists)
        return facts

    async def _owned_project_resource_facts(
        self, operation: object, facts: AuthorizationRequest, project_id: UUID
    ) -> AuthorizationRequest:
        operation_id = self._uuid_attr(operation, "operation_id")
        if operation_id is not None:
            result = await self._session.execute(
                select(ResourceOperationRow.id, ResourceRow.owner_id)
                .join(ResourceRow, ResourceRow.id == ResourceOperationRow.resource_id)
                .where(
                    ResourceOperationRow.id == operation_id,
                    ResourceRow.project_id == project_id,
                )
                .with_for_update(of=ResourceRow)
            )
            row = result.first()
            return replace(
                facts,
                owner_id=row.owner_id if row is not None else None,
                target_exists=row is not None,
            )
        resource_id = self._uuid_attr(operation, "resource_id")
        if resource_id is not None:
            row = await self._session.scalar(
                select(ResourceRow)
                .where(ResourceRow.id == resource_id, ResourceRow.project_id == project_id)
                .with_for_update()
            )
            return replace(
                facts,
                owner_id=row.owner_id if row is not None else None,
                target_exists=row is not None,
            )
        deployment_id = self._uuid_attr(operation, "deployment_id")
        if deployment_id is not None:
            exists = await self._session.scalar(
                select(ApplicationDeploymentRow.id)
                .where(
                    ApplicationDeploymentRow.id == deployment_id,
                    ApplicationDeploymentRow.project_id == project_id,
                )
                .with_for_update(read=True)
            )
            return replace(facts, target_exists=exists is not None)
        build_id = self._uuid_attr(operation, "build_id")
        if build_id is not None:
            exists = await self._session.scalar(
                select(ImageBuildRow.id)
                .where(ImageBuildRow.id == build_id, ImageBuildRow.project_id == project_id)
                .with_for_update(read=True)
            )
            return replace(facts, target_exists=exists is not None)
        instance_id = self._uuid_attr(operation, "instance_id")
        if instance_id is not None:
            row = await self._session.scalar(
                select(EnvironmentInstanceRow)
                .where(
                    EnvironmentInstanceRow.id == instance_id,
                    EnvironmentInstanceRow.project_id == project_id,
                )
                .with_for_update()
            )
            return replace(
                facts,
                owner_id=row.owner_id if row is not None else None,
                target_exists=row is not None,
            )
        preparation_id = self._uuid_attr(operation, "preparation_id")
        if preparation_id is not None:
            exists = await self._session.scalar(
                select(SourcePreparationRow.id).where(
                    SourcePreparationRow.id == preparation_id,
                    SourcePreparationRow.project_id == project_id,
                )
            )
            return replace(facts, target_exists=exists is not None)
        creation_id = self._uuid_attr(operation, "creation_id")
        if creation_id is not None:
            creation_result = await self._session.execute(
                select(PrivateRepositoryCreationRow.id, PrivateRepositoryCreationRow.requested_by)
                .where(
                    PrivateRepositoryCreationRow.id == creation_id,
                    PrivateRepositoryCreationRow.project_id == project_id,
                )
                .with_for_update(read=True)
            )
            target = creation_result.first()
            return replace(
                facts,
                owner_id=target.requested_by if target is not None else None,
                target_exists=target is not None,
            )
        import_id = self._uuid_attr(operation, "import_id")
        if import_id is not None:
            import_result = await self._session.execute(
                select(SourceImportRow.id, SourceImportRow.requested_by)
                .where(
                    SourceImportRow.id == import_id,
                    SourceImportRow.project_id == project_id,
                )
                .with_for_update(read=True)
            )
            target = import_result.first()
            return replace(
                facts,
                owner_id=target.requested_by if target is not None else None,
                target_exists=target is not None,
            )
        return facts

    async def _repository_id_for(
        self,
        row_type: (
            type[SourcePreparationRow]
            | type[ServiceRow]
            | type[ApplicationDeploymentRow]
            | type[ImageBuildRow]
        ),
        project_id: UUID,
        target_id: UUID,
    ) -> UUID | None:
        return cast(
            UUID | None,
            await self._session.scalar(
                select(row_type.repository_id).where(
                    row_type.id == target_id,
                    row_type.project_id == project_id,
                )
            ),
        )

    async def _repository_for_preparation(
        self, project_id: UUID, preparation_id: UUID
    ) -> UUID | None:
        return await self._repository_id_for(SourcePreparationRow, project_id, preparation_id)

    async def _service_repository(
        self, project_id: UUID, service_id: UUID
    ) -> tuple[UUID | None, bool]:
        repository_id = await self._repository_id_for(ServiceRow, project_id, service_id)
        return repository_id, repository_id is not None

    async def _repository_for_deployment(
        self, project_id: UUID, deployment_id: UUID
    ) -> UUID | None:
        return await self._repository_id_for(ApplicationDeploymentRow, project_id, deployment_id)

    async def _repository_for_build(self, project_id: UUID, build_id: UUID) -> UUID | None:
        return await self._repository_id_for(ImageBuildRow, project_id, build_id)

    async def _repository_access(
        self, project_id: UUID, repository_id: UUID, user_id: UUID
    ) -> tuple[bool, str | None]:
        result = await self._session.execute(
            select(RepositoryRow.id, RepositoryAccessRow.role)
            .select_from(RepositoryRow)
            .outerjoin(
                RepositoryAccessRow,
                (RepositoryAccessRow.repository_id == RepositoryRow.id)
                & (RepositoryAccessRow.user_id == user_id),
            )
            .where(RepositoryRow.id == repository_id, RepositoryRow.project_id == project_id)
            .with_for_update(read=True, of=RepositoryRow)
        )
        row = result.first()
        return (False, None) if row is None else (True, row.role)

    @staticmethod
    def _uuid_attr(operation: object, name: str) -> UUID | None:
        value = getattr(operation, name, None)
        return value if isinstance(value, UUID) else None
