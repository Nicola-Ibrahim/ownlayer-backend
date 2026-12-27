import asyncio
from uuid import uuid4

import pytest

from hub.application.shared.errors import HubApplicationError
from hub.application.source_control.repositories.grant_repository_access import (
    GrantRepositoryAccessCommand,
    GrantRepositoryAccessHandler,
)
from hub.domain.projects.membership import ProjectMembership, ProjectMembershipState, ProjectRole
from hub.domain.source_control.connection import SourceControlConnection, SourceControlProvider
from hub.domain.source_control.repository import ConnectedRepository


class RepositoryAccessStoreFake:
    def __init__(self) -> None:
        integration = SourceControlConnection(
            uuid4(),
            uuid4(),
            SourceControlProvider.GITHUB,
            "owner",
            uuid4(),
            installation_id=456,
            account_id=789,
            github_user_id=987654,
            github_user_login="octocat",
        )
        self.project_id = integration.project_id
        self.repository = integration.connect_repository(
            repository_id=uuid4(),
            provider_repository_id="123",
            slug="owner/repository",
            web_url="https://github.com/owner/repository",
            default_branch="main",
        )
        self.grants = []
        self.events = []

    async def get_repository_state(
        self, *, project_id, repository_id
    ) -> ConnectedRepository | None:
        self.events.append("repository")
        if project_id == self.project_id and repository_id == self.repository.id:
            return self.repository
        return None

    async def grant_repository_access(self, access) -> None:
        self.events.append("grant")
        self.grants.append(access)


class MembershipRepository:
    def __init__(self, state: ProjectMembershipState) -> None:
        self.state = state
        self.requested = None
        self.events = []

    async def membership_state(self, *, user_id, project_id) -> ProjectMembershipState:
        self.events.append("membership")
        self.requested = (user_id, project_id)
        return self.state


def test_repository_access_requires_active_project_member() -> None:
    integrations = RepositoryAccessStoreFake()
    user_id = uuid4()
    membership = ProjectMembership(user_id, integrations.project_id, ProjectRole.DEVELOPER)
    memberships = MembershipRepository(
        ProjectMembershipState(active_user=False, membership=membership, active_admin_count=0)
    )
    memberships.events = integrations.events
    handler = GrantRepositoryAccessHandler(integrations, memberships)

    with pytest.raises(HubApplicationError) as error:
        asyncio.run(
            handler.execute(
                GrantRepositoryAccessCommand(
                    project_id=integrations.project_id,
                    repository_id=integrations.repository.id,
                    user_id=user_id,
                    role="editor",
                )
            )
        )

    assert error.value.code == "project_member_required"
    assert integrations.grants == []
    assert memberships.requested == (user_id, integrations.project_id)
    assert integrations.events == ["membership"]


def test_repository_access_is_granted_to_active_project_member() -> None:
    integrations = RepositoryAccessStoreFake()
    user_id = uuid4()
    membership = ProjectMembership(user_id, integrations.project_id, ProjectRole.DEVELOPER)
    memberships = MembershipRepository(
        ProjectMembershipState(active_user=True, membership=membership, active_admin_count=1)
    )
    memberships.events = integrations.events
    handler = GrantRepositoryAccessHandler(integrations, memberships)

    result = asyncio.run(
        handler.execute(
            GrantRepositoryAccessCommand(
                project_id=integrations.project_id,
                repository_id=integrations.repository.id,
                user_id=user_id,
                role="editor",
            )
        )
    )

    assert result.user_id == user_id
    assert integrations.grants[0].user_id == user_id
    assert integrations.grants[0].project_id == integrations.project_id
    assert integrations.events == ["membership", "repository", "grant"]


def test_repository_access_is_not_restored_while_repository_is_disconnected() -> None:
    integrations = RepositoryAccessStoreFake()
    integrations.repository = integrations.repository.disconnect()
    user_id = uuid4()
    membership = ProjectMembership(user_id, integrations.project_id, ProjectRole.DEVELOPER)
    memberships = MembershipRepository(
        ProjectMembershipState(active_user=True, membership=membership, active_admin_count=1)
    )
    memberships.events = integrations.events
    handler = GrantRepositoryAccessHandler(integrations, memberships)

    with pytest.raises(HubApplicationError) as error:
        asyncio.run(
            handler.execute(
                GrantRepositoryAccessCommand(
                    project_id=integrations.project_id,
                    repository_id=integrations.repository.id,
                    user_id=user_id,
                    role="editor",
                )
            )
        )

    assert error.value.code == "repository_access_rejected"
    assert integrations.grants == []
