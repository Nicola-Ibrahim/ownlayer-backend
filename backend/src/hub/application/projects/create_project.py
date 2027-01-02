"""Create a tenant-owned project and its initial project administrator."""

from typing import ClassVar
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field

from backend_core.mediator import AuthorizationMetadata, Command, command_handler
from hub.application.interfaces.onboarding import ProjectOnboardingRepository
from hub.application.interfaces.organizations import OrganizationRepository
from hub.application.interfaces.projects import ProjectMembershipRepository, ProjectRepository
from hub.application.interfaces.resources import ResourceRepository
from hub.application.shared.errors import HubApplicationError
from hub.domain.errors import DomainError
from hub.domain.hosting.onboarding import ProjectOnboarding
from hub.domain.projects.membership import ProjectMembership, ProjectRole
from hub.domain.projects.project import Project, ProjectName
from hub.domain.resources.capacity import ProjectQuotaConfiguration
from identity.application.authentication.session_validation import AuthenticatedPrincipal


class CreateProjectResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    project_id: UUID
    organization_id: UUID
    name: str


class CreateProjectCommand(BaseModel, Command[CreateProjectResult]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="projects.create_customer", resource="organization"
    )
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    organization_id: UUID
    name: str = Field(min_length=1, max_length=100)


@command_handler(CreateProjectCommand)
class CreateProjectHandler:
    def __init__(
        self,
        projects: ProjectRepository,
        organizations: OrganizationRepository,
        memberships: ProjectMembershipRepository,
        resources: ResourceRepository,
        onboardings: ProjectOnboardingRepository,
        quota_policy: ProjectQuotaConfiguration,
        principal: AuthenticatedPrincipal,
    ) -> None:
        self._projects = projects
        self._organizations = organizations
        self._memberships = memberships
        self._resources = resources
        self._onboardings = onboardings
        self._quota_policy = quota_policy
        self._principal = principal

    async def execute(self, command: CreateProjectCommand) -> CreateProjectResult:
        organization = await self._organizations.get_for_update(command.organization_id)
        if organization is None or not organization.active:
            raise HubApplicationError(
                "organization_not_found", "Organization not found", kind="not_found"
            )
        try:
            organization.require_project_slot(
                current_projects=await self._projects.count_for_organization(organization.id)
            )
        except DomainError as error:
            raise HubApplicationError(
                "organization_project_limit",
                "The organization cannot create another project",
                kind="conflict",
            ) from error
        project = Project.create(
            project_id=uuid4(),
            organization_id=command.organization_id,
            name=ProjectName(command.name),
        )
        await self._projects.add(project)
        await self._memberships.save_membership(
            ProjectMembership(self._principal.user_id, project.id, ProjectRole.ADMIN)
        )
        await self._resources.initialize_project_quota(
            project.id, self._quota_policy.default_capacity
        )
        if not await self._onboardings.add(
            ProjectOnboarding.start(
                onboarding_id=uuid4(),
                project_id=project.id,
                organization_id=project.organization_id,
            )
        ):
            raise HubApplicationError(
                "project_onboarding_conflict",
                "Project onboarding could not be initialized",
                kind="conflict",
            )
        return CreateProjectResult(
            project_id=project.id,
            organization_id=project.organization_id,
            name=project.name.value,
        )
