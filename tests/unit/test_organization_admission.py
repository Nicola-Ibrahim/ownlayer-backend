"""Organization admission caps are enforced in the application transaction."""

import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest

from backend_core.result import Result
from hub.application.organizations.accept_organization_invitation import (
    AcceptOrganizationInvitationCommand,
    AcceptOrganizationInvitationHandler,
)
from hub.application.organizations.invite_organization_member import (
    InviteOrganizationMemberCommand,
    InviteOrganizationMemberHandler,
)
from hub.application.organizations.list_organization_members import (
    ListOrganizationMembersHandler,
    ListOrganizationMembersQuery,
)
from hub.application.organizations.transfer_organization_ownership import (
    TransferOrganizationOwnershipCommand,
    TransferOrganizationOwnershipHandler,
)
from hub.application.organizations.update_admission_limits import (
    UpdateOrganizationAdmissionLimitsCommand,
    UpdateOrganizationAdmissionLimitsHandler,
)
from hub.application.projects.create_project import (
    CreateProjectCommand,
    CreateProjectHandler,
)
from hub.application.shared.errors import HubApplicationError
from hub.domain.organizations.organization import (
    Organization,
    OrganizationInvitation,
    OrganizationMembership,
    OrganizationRole,
)
from identity.application.authentication.session_validation import AuthenticatedPrincipal
from identity.application.users.account_facts import (
    ActiveUserIdsResult,
    GetActiveUserIdsQuery,
    LockedUserIdsResult,
    LockUserIdsCommand,
)

NOW = datetime.now(UTC)


def identity_facade(*, active: set[UUID], locked: set[UUID] | None = None):
    class Facade:
        async def query(self, query):
            assert isinstance(query, GetActiveUserIdsQuery)
            return Result.ok(ActiveUserIdsResult(user_ids=tuple(active)))

        async def execute(self, command):
            assert isinstance(command, LockUserIdsCommand)
            return Result.ok(LockedUserIdsResult(user_ids=tuple(locked or ())))

    return Facade()


def test_project_admission_limit_is_checked_before_creating_project():
    organization_id = uuid4()
    projects, organizations, memberships, resources, onboardings = (AsyncMock() for _ in range(5))
    organizations.get_for_update.return_value = Organization(
        organization_id, "team", NOW, max_projects=2
    )
    projects.count_for_organization.return_value = 2
    handler = CreateProjectHandler(
        projects,
        organizations,
        memberships,
        resources,
        onboardings,
        AsyncMock(),
        AuthenticatedPrincipal(uuid4(), uuid4()),
    )

    with pytest.raises(HubApplicationError, match="cannot create another project") as failure:
        asyncio.run(
            handler.execute(CreateProjectCommand(organization_id=organization_id, name="new"))
        )

    assert failure.value.code == "organization_project_limit"
    projects.add.assert_not_awaited()
    onboardings.add.assert_not_awaited()


def test_pending_organization_invitation_reserves_a_member_slot():
    organization_id, invited_user = uuid4(), uuid4()
    organizations = AsyncMock()
    organizations.get_for_update.return_value = Organization(
        organization_id, "team", NOW, max_members=2
    )
    organizations.reserved_member_count.return_value = 2
    handler = InviteOrganizationMemberHandler(
        organizations,
        identity_facade(active={invited_user}),
        AuthenticatedPrincipal(uuid4(), uuid4()),
    )

    with pytest.raises(HubApplicationError) as failure:
        asyncio.run(
            handler.execute(
                InviteOrganizationMemberCommand(
                    organization_id=organization_id, user_id=invited_user
                )
            )
        )

    assert failure.value.code == "organization_member_limit"
    organizations.invite.assert_not_awaited()


def test_member_invitation_succeeds_when_a_reserved_seat_is_available():
    organization_id, invited_user = uuid4(), uuid4()
    organizations = AsyncMock()
    organizations.get_for_update.return_value = Organization(
        organization_id, "team", NOW, max_members=3
    )
    organizations.reserved_member_count.return_value = 2
    organizations.get_membership_for_update.return_value = None
    handler = InviteOrganizationMemberHandler(
        organizations,
        identity_facade(active={invited_user}),
        AuthenticatedPrincipal(uuid4(), uuid4()),
    )

    result = asyncio.run(
        handler.execute(
            InviteOrganizationMemberCommand(organization_id=organization_id, user_id=invited_user)
        )
    )

    assert result.organization_id == organization_id
    assert result.role == OrganizationRole.MEMBER.value
    organizations.invite.assert_awaited_once()


def test_acceptance_revalidates_member_limit_after_invitation_was_issued():
    organization_id, user_id, invitation_id = uuid4(), uuid4(), uuid4()
    invitation = OrganizationInvitation(
        id=invitation_id,
        organization_id=organization_id,
        user_id=user_id,
        role=OrganizationRole.MEMBER,
        invited_by=uuid4(),
        created_at=NOW,
        expires_at=NOW + timedelta(days=1),
    )
    organizations = AsyncMock()
    organizations.invitation_organization_id.return_value = organization_id
    organizations.get_for_update.return_value = Organization(
        organization_id, "team", NOW, max_members=1
    )
    organizations.get_invitation_for_update.return_value = invitation
    organizations.reserved_member_count.return_value = 1
    handler = AcceptOrganizationInvitationHandler(
        organizations, AuthenticatedPrincipal(user_id, uuid4())
    )

    with pytest.raises(HubApplicationError) as failure:
        asyncio.run(
            handler.execute(AcceptOrganizationInvitationCommand(invitation_id=invitation_id))
        )

    assert failure.value.code == "organization_member_limit"
    organizations.accept_invitation.assert_not_awaited()


def test_invitation_acceptance_uses_available_organization_seat():
    organization_id, user_id, invitation_id = uuid4(), uuid4(), uuid4()
    invitation = OrganizationInvitation(
        id=invitation_id,
        organization_id=organization_id,
        user_id=user_id,
        role=OrganizationRole.MEMBER,
        invited_by=uuid4(),
        created_at=NOW - timedelta(minutes=1),
        expires_at=NOW + timedelta(days=1),
    )
    organizations = AsyncMock()
    organizations.invitation_organization_id.return_value = organization_id
    organizations.get_for_update.return_value = Organization(
        organization_id, "team", NOW - timedelta(days=1), max_members=2
    )
    organizations.get_invitation_for_update.return_value = invitation
    organizations.reserved_member_count.return_value = 1
    organizations.get_membership_for_update.return_value = None
    handler = AcceptOrganizationInvitationHandler(
        organizations, AuthenticatedPrincipal(user_id, uuid4())
    )

    result = asyncio.run(
        handler.execute(AcceptOrganizationInvitationCommand(invitation_id=invitation_id))
    )

    assert result.organization_id == organization_id
    assert result.user_id == user_id
    assert result.role == OrganizationRole.MEMBER.value
    organizations.accept_invitation.assert_awaited_once()


def test_admission_limits_are_persisted_through_the_organization_repository():
    organization_id = uuid4()
    organizations = AsyncMock()
    organizations.get_for_update.return_value = Organization(organization_id, "team", NOW)
    organizations.save_admission_limits.return_value = True
    handler = UpdateOrganizationAdmissionLimitsHandler(organizations)

    result = asyncio.run(
        handler.execute(
            UpdateOrganizationAdmissionLimitsCommand(
                organization_id=organization_id, max_projects=4, max_members=8
            )
        )
    )

    assert result.organization_id == organization_id
    assert result.max_projects == 4
    assert result.max_members == 8
    saved = organizations.save_admission_limits.await_args.args[0]
    assert saved.max_projects == 4
    assert saved.max_members == 8


def test_organization_owner_can_transfer_ownership_to_an_active_member():
    organization_id, owner_id, member_id = uuid4(), uuid4(), uuid4()
    organizations = AsyncMock()
    organizations.get_for_update.return_value = Organization(organization_id, "team", NOW)
    organizations.get_membership_for_update.side_effect = (
        OrganizationMembership(organization_id, owner_id, OrganizationRole.OWNER, NOW),
        OrganizationMembership(organization_id, member_id, OrganizationRole.ADMIN, NOW),
    )
    organizations.save_membership.return_value = True
    handler = TransferOrganizationOwnershipHandler(
        organizations,
        identity_facade(active={member_id}, locked={member_id}),
        AuthenticatedPrincipal(owner_id, uuid4()),
    )

    result = asyncio.run(
        handler.execute(
            TransferOrganizationOwnershipCommand(
                organization_id=organization_id,
                new_owner_user_id=member_id,
            )
        )
    )

    assert result.previous_owner_user_id == owner_id
    assert result.owner_user_id == member_id
    persisted = [call.args[0] for call in organizations.save_membership.await_args_list]
    assert [member.role for member in persisted] == [OrganizationRole.ADMIN, OrganizationRole.OWNER]


def test_organization_ownership_transfer_rejects_an_inactive_successor():
    organization_id, owner_id, member_id = uuid4(), uuid4(), uuid4()
    organizations = AsyncMock()
    organizations.get_for_update.return_value = Organization(organization_id, "team", NOW)
    organizations.get_membership_for_update.side_effect = (
        OrganizationMembership(organization_id, owner_id, OrganizationRole.OWNER, NOW),
        OrganizationMembership(organization_id, member_id, OrganizationRole.ADMIN, NOW),
    )
    handler = TransferOrganizationOwnershipHandler(
        organizations,
        identity_facade(active=set(), locked={member_id}),
        AuthenticatedPrincipal(owner_id, uuid4()),
    )

    with pytest.raises(HubApplicationError) as failure:
        asyncio.run(
            handler.execute(
                TransferOrganizationOwnershipCommand(
                    organization_id=organization_id,
                    new_owner_user_id=member_id,
                )
            )
        )

    assert failure.value.code == "organization_member_not_found"
    organizations.save_membership.assert_not_awaited()


def test_organization_member_list_returns_scoped_domain_membership():
    organization_id, owner_id, member_id = uuid4(), uuid4(), uuid4()
    reader = AsyncMock()
    reader.list_member_page.return_value = (
        OrganizationMembership(organization_id, owner_id, OrganizationRole.OWNER, NOW),
        OrganizationMembership(organization_id, member_id, OrganizationRole.MEMBER, NOW),
    )
    handler = ListOrganizationMembersHandler(reader)

    result = asyncio.run(
        handler.execute(ListOrganizationMembersQuery(organization_id=organization_id))
    )

    assert [(member.user_id, member.role) for member in result.items] == [
        (owner_id, OrganizationRole.OWNER.value),
        (member_id, OrganizationRole.MEMBER.value),
    ]
    reader.list_member_page.assert_awaited_once_with(organization_id, after=None, limit=51)
