"""Project membership removal relies on scoped database cascades for repository grants."""

import asyncio
from uuid import uuid4

import pytest

from hub.application.projects.manage_project_membership import (
    ManageProjectMembershipCommand,
    ManageProjectMembershipHandler,
)
from hub.application.shared.errors import HubApplicationError
from hub.domain.projects.membership import ProjectMembership, ProjectMembershipState, ProjectRole
from identity.application.authentication.session_validation import AuthenticatedPrincipal


def test_removing_project_member_persists_membership_removal() -> None:
    project_id, user_id, actor_id = uuid4(), uuid4(), uuid4()
    events: list[tuple[str, object]] = []

    class Memberships:
        async def membership_state(self, *, user_id, project_id, actor_id=None):
            assert (user_id, project_id) == (member_id, project_id_expected)
            assert actor_id == actor_id_expected
            return ProjectMembershipState(
                active_user=True,
                membership=ProjectMembership(member_id, project_id_expected, ProjectRole.DEVELOPER),
                active_admin_count=1,
                actor_is_active_admin=True,
            )

        async def remove_membership(self, *, project_id, user_id):
            events.append(("remove", (project_id, user_id)))

    member_id, project_id_expected = user_id, project_id
    actor_id_expected = actor_id
    handler = ManageProjectMembershipHandler(
        Memberships(), AuthenticatedPrincipal(actor_id, uuid4())
    )
    result = asyncio.run(
        handler.execute(
            ManageProjectMembershipCommand(project_id=project_id, user_id=user_id, role=None)
        )
    )

    assert result.role is None
    assert events == [("remove", (project_id, user_id))]


def test_stale_admin_permission_is_rejected_inside_membership_transaction() -> None:
    project_id, user_id, actor_id = uuid4(), uuid4(), uuid4()

    class Memberships:
        async def membership_state(self, *, user_id, project_id, actor_id=None):
            assert actor_id == actor_id_expected
            return ProjectMembershipState(
                active_user=True,
                membership=ProjectMembership(user_id, project_id, ProjectRole.DEVELOPER),
                active_admin_count=1,
                actor_is_active_admin=False,
            )

        async def remove_membership(self, *, project_id, user_id):
            raise AssertionError("A stale administrator must not change project membership")

    actor_id_expected = actor_id
    handler = ManageProjectMembershipHandler(
        Memberships(), AuthenticatedPrincipal(actor_id, uuid4())
    )
    command = ManageProjectMembershipCommand(project_id=project_id, user_id=user_id, role=None)

    with pytest.raises(HubApplicationError) as raised:
        asyncio.run(handler.execute(command))

    assert raised.value.kind == "forbidden"
