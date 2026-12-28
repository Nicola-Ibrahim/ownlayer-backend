"""Read current Hub permissions and resource facts inside the ACTION session."""

from abc import ABC, abstractmethod
from dataclasses import replace
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from hub.authorization import authorization_facts
from hub.infra.persistence.authorization import (
    build_repository_for_operation,
    deployment_repository_for_operation,
    repository_role_for_operation,
    target_project_id,
    trusted_ownership_facts,
)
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
from hub.infra.persistence.projects.models import ProjectRow
from hub.infra.persistence.resource_request_authority import project_roles_for_operation
from hub.infra.persistence.services.models import ServiceRow
from hub.infra.persistence.source_control.models import SourceControlConnectionRow
from hub.infra.persistence.source_control.preparation_models import SourcePreparationRow
from identity.contracts import IdentityUserDirectory
from shared.authorization.models import AuthorizationRequest
from shared.mediator.messages import Command, Query


class AuthorizationFactsReader(ABC):
    @abstractmethod
    async def read(
        self, *, subject_id: UUID, operation: Command[Any] | Query[Any]
    ) -> AuthorizationRequest: ...


class SQLAlchemyAuthorizationFactsReader(AuthorizationFactsReader):
    def __init__(self, session: AsyncSession, identity_users: IdentityUserDirectory) -> None:
        self._session = session
        self._identity_users = identity_users

    async def read(
        self, *, subject_id: UUID, operation: Command[Any] | Query[Any]
    ) -> AuthorizationRequest:
        requested_project = getattr(operation, "project_id", None)
        resource_project = await target_project_id(self._session, operation)
        actual_project = resource_project or requested_project
        organization_id = getattr(operation, "organization_id", None)
        invitation_id = getattr(operation, "invitation_id", None)
        invited_user_id = None
        if isinstance(invitation_id, UUID):
            invite = await self._session.execute(
                select(
                    OrganizationInvitationRow.organization_id,
                    OrganizationInvitationRow.user_id,
                )
                .where(OrganizationInvitationRow.id == invitation_id)
                .with_for_update(read=True)
            )
            invitation_fact = invite.one_or_none()
            if invitation_fact is not None:
                organization_id, invited_user_id = invitation_fact
        if actual_project is not None:
            organization_id = await self._session.scalar(
                select(ProjectRow.organization_id).where(ProjectRow.id == actual_project)
            )
        organization_role = None
        if isinstance(organization_id, UUID):
            organization_role = await self._session.scalar(
                select(OrganizationMembershipRow.role).where(
                    OrganizationMembershipRow.organization_id == organization_id,
                    OrganizationMembershipRow.user_id == subject_id,
                    OrganizationMembershipRow.active.is_(True),
                    OrganizationMembershipRow.organization_id.in_(
                        select(OrganizationRow.id).where(OrganizationRow.active.is_(True))
                    ),
                )
            )
        role = None
        if actual_project is not None:
            role = (
                await project_roles_for_operation(
                    self._session,
                    self._identity_users,
                    subject_id,
                    (actual_project,),
                    membership_target_id=getattr(operation, "user_id", None),
                )
            ).get(actual_project)

        facts = authorization_facts(
            operation,
            actor_id=subject_id,
            project_id=actual_project,
            role=role,
        )
        facts = replace(facts, requested_project_id=requested_project)
        if isinstance(invitation_id, UUID):
            facts = replace(facts, target_exists=invited_user_id is not None)
        if isinstance(organization_id, UUID):
            organization_exists = await self._session.scalar(
                select(OrganizationRow.id).where(
                    OrganizationRow.id == organization_id,
                    OrganizationRow.active.is_(True),
                )
            )
            facts = replace(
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
            if isinstance(invitation_id, UUID) and organization_exists is None:
                facts = replace(facts, target_exists=False)
            new_owner_user_id = getattr(operation, "new_owner_user_id", None)
            if isinstance(new_owner_user_id, UUID):
                target_membership = await self._session.scalar(
                    select(OrganizationMembershipRow.user_id).where(
                        OrganizationMembershipRow.organization_id == organization_id,
                        OrganizationMembershipRow.user_id == new_owner_user_id,
                        OrganizationMembershipRow.active.is_(True),
                    )
                )
                active_users = await self._identity_users.active_user_ids((new_owner_user_id,))
                facts = replace(
                    facts,
                    target_exists=(
                        organization_exists is not None
                        and target_membership == new_owner_user_id
                        and new_owner_user_id in active_users
                    ),
                )
        server_id = getattr(operation, "server_id", None)
        if isinstance(server_id, UUID) and isinstance(organization_id, UUID):
            server_exists = await self._session.scalar(
                select(CustomerVpsRow.id)
                .where(
                    CustomerVpsRow.id == server_id,
                    CustomerVpsRow.organization_id == organization_id,
                )
                .with_for_update(read=True)
            )
            facts = replace(facts, target_exists=server_exists is not None)
        connection_id = getattr(operation, "connection_id", None)
        if isinstance(connection_id, UUID) and isinstance(organization_id, UUID):
            connection_exists = await self._session.scalar(
                select(AwsCustomerConnectionRow.id)
                .where(
                    AwsCustomerConnectionRow.id == connection_id,
                    AwsCustomerConnectionRow.organization_id == organization_id,
                )
                .with_for_update(read=True)
            )
            facts = replace(facts, target_exists=connection_exists is not None)
        stack_id = getattr(operation, "stack_id", None)
        if isinstance(stack_id, UUID) and isinstance(organization_id, UUID):
            stack_exists = await self._session.scalar(
                select(TerraformStackRow.id)
                .where(
                    TerraformStackRow.id == stack_id,
                    TerraformStackRow.organization_id == organization_id,
                )
                .with_for_update(read=True)
            )
            facts = replace(facts, target_exists=stack_exists is not None)
        run_id = getattr(operation, "run_id", None)
        if isinstance(run_id, UUID) and isinstance(organization_id, UUID):
            run_statement = select(TerraformRunRow.id).where(
                TerraformRunRow.id == run_id,
                TerraformRunRow.organization_id == organization_id,
            )
            if isinstance(stack_id, UUID):
                run_statement = run_statement.where(TerraformRunRow.stack_id == stack_id)
            run_exists = await self._session.scalar(run_statement.with_for_update(read=True))
            facts = replace(facts, target_exists=run_exists is not None)
        if actual_project is not None:
            facts = await trusted_ownership_facts(self._session, operation, actual_project, facts)

        connector_id = getattr(operation, "connector_id", None)
        if isinstance(connector_id, UUID) and actual_project is not None:
            connector = await self._session.scalar(
                select(SourceControlConnectionRow.id)
                .where(
                    SourceControlConnectionRow.id == connector_id,
                    SourceControlConnectionRow.project_id == actual_project,
                )
                .with_for_update(read=True)
            )
            facts = replace(facts, target_exists=connector is not None)

        repository_id = getattr(operation, "repository_id", None)
        if not isinstance(repository_id, UUID):
            repository_id = getattr(operation, "source_repository_id", None)
        preparation_id = getattr(operation, "preparation_id", None)
        if isinstance(preparation_id, UUID) and actual_project is not None:
            repository_id = await self._session.scalar(
                select(SourcePreparationRow.repository_id).where(
                    SourcePreparationRow.id == preparation_id,
                    SourcePreparationRow.project_id == actual_project,
                )
            )
        service_id = getattr(operation, "service_id", None)
        service_exists: bool | None = None
        if isinstance(service_id, UUID) and actual_project is not None:
            service_fact = await self._session.execute(
                select(ServiceRow.repository_id).where(
                    ServiceRow.id == service_id,
                    ServiceRow.project_id == actual_project,
                )
            )
            repository_id = service_fact.scalar_one_or_none()
            service_exists = repository_id is not None
        deployment_id = getattr(operation, "deployment_id", None)
        if isinstance(deployment_id, UUID) and actual_project is not None:
            repository_id = await deployment_repository_for_operation(
                self._session,
                project_id=actual_project,
                deployment_id=deployment_id,
            )
        build_id = getattr(operation, "build_id", None)
        if isinstance(build_id, UUID) and actual_project is not None:
            repository_id = await build_repository_for_operation(
                self._session,
                project_id=actual_project,
                build_id=build_id,
            )
        if isinstance(repository_id, UUID) and actual_project is not None:
            exists, repository_role = await repository_role_for_operation(
                self._session,
                project_id=actual_project,
                repository_id=repository_id,
                user_id=subject_id,
            )
            facts = replace(
                facts,
                repository_role=repository_role,
                target_exists=exists,
            )
        if service_exists is not None:
            facts = replace(facts, target_exists=service_exists)
        return facts
