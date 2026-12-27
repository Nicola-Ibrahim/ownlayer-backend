"""Project administrator bootstrap is safe to retry."""

import asyncio
from datetime import UTC, datetime
from uuid import uuid4

from hub.application.projects.bootstrap_project_admin import (
    BootstrapProjectAdminCommand,
    BootstrapProjectAdminHandler,
    ProjectAdminBootstrapped,
)
from hub.domain.projects.membership import ProjectMembership, ProjectMembershipState, ProjectRole


def test_bootstrap_existing_active_admin_returns_typed_success_without_rewriting() -> None:
    project_id, user_id = uuid4(), uuid4()

    class Memberships:
        async def membership_state(self, *, user_id, project_id):
            return ProjectMembershipState(
                active_user=True,
                membership=ProjectMembership(user_id, project_id, ProjectRole.ADMIN),
                active_admin_count=1,
            )

        async def save_membership(self, membership):
            raise AssertionError("An existing bootstrap membership must not be rewritten")

    result = asyncio.run(
        BootstrapProjectAdminHandler(Memberships()).execute(
            BootstrapProjectAdminCommand(
                project_id=project_id,
                user_id=user_id,
                now=datetime.now(UTC),
            )
        )
    )

    assert isinstance(result, ProjectAdminBootstrapped)
    assert result.project_id == project_id
    assert result.user_id == user_id
    assert result.role == "admin"
