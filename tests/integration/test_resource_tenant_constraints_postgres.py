"""PostgreSQL constraints protect project and environment tenant boundaries."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

pytestmark = pytest.mark.postgres


def test_resource_cannot_reference_an_environment_from_another_project(postgres_engine):
    organization_id, owner_id = uuid4(), uuid4()
    first_project_id, second_project_id = uuid4(), uuid4()
    first_environment_id, second_environment_id = uuid4(), uuid4()
    now = datetime.now(UTC)
    with postgres_engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO organizations (id, name, created_at, active) "
                "VALUES (:id, 'resource tenant test', :created_at, true)"
            ),
            {"id": organization_id, "created_at": now},
        )
        connection.execute(
            text(
                "INSERT INTO users (id, username, is_active, created_at, security_version) "
                "VALUES (:id, :username, true, :created_at, 1)"
            ),
            {"id": owner_id, "username": f"resource-owner-{owner_id}", "created_at": now},
        )
        connection.execute(
            text(
                "INSERT INTO projects (id, organization_id, name, created_at) "
                "VALUES (:id, :organization_id, :name, :created_at)"
            ),
            [
                {
                    "id": first_project_id,
                    "organization_id": organization_id,
                    "name": f"resource-project-one-{first_project_id}",
                    "created_at": now,
                },
                {
                    "id": second_project_id,
                    "organization_id": organization_id,
                    "name": f"resource-project-two-{second_project_id}",
                    "created_at": now,
                },
            ],
        )
        connection.execute(
            text(
                "INSERT INTO project_environments "
                "(id, organization_id, project_id, name, lifetime, maximum_lifetime_seconds) "
                "VALUES (:id, :organization_id, :project_id, 'development', 'persistent', NULL)"
            ),
            [
                {
                    "id": first_environment_id,
                    "organization_id": organization_id,
                    "project_id": first_project_id,
                },
                {
                    "id": second_environment_id,
                    "organization_id": organization_id,
                    "project_id": second_project_id,
                },
            ],
        )

    with pytest.raises(IntegrityError) as error:
        with postgres_engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO resources ("
                    "id, environment_id, owner_id, project_id, display_name, template_id, "
                    "target_id, size_id, configuration, desired_state, status, revision, "
                    "generation, installation_id, created_at, expires_at"
                    ") VALUES ("
                    ":id, :environment_id, :owner_id, :project_id, 'test resource', 'postgres', "
                    "'local', 'small', '{}'::jsonb, 'running', 'pending', 1, 1, :installation_id, "
                    ":created_at, :expires_at)"
                ),
                {
                    "id": uuid4(),
                    "environment_id": second_environment_id,
                    "owner_id": owner_id,
                    "project_id": first_project_id,
                    "installation_id": uuid4(),
                    "created_at": now,
                    "expires_at": now + timedelta(days=365),
                },
            )

    assert error.value.orig.diag.constraint_name == "fk_resource_project_environment"


def test_idempotency_cannot_pair_a_project_resource_with_another_resource_operation(
    postgres_engine,
):
    organization_id, owner_id = uuid4(), uuid4()
    first_project_id, second_project_id = uuid4(), uuid4()
    first_resource_id, second_resource_id = uuid4(), uuid4()
    operation_id = uuid4()
    now = datetime.now(UTC)
    with postgres_engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO organizations (id, name, created_at, active) "
                "VALUES (:id, 'idempotency tenant test', :created_at, true)"
            ),
            {"id": organization_id, "created_at": now},
        )
        connection.execute(
            text(
                "INSERT INTO users (id, username, is_active, created_at, security_version) "
                "VALUES (:id, :username, true, :created_at, 1)"
            ),
            {"id": owner_id, "username": f"idempotency-owner-{owner_id}", "created_at": now},
        )
        connection.execute(
            text(
                "INSERT INTO projects (id, organization_id, name, created_at) "
                "VALUES (:id, :organization_id, :name, :created_at)"
            ),
            [
                {
                    "id": first_project_id,
                    "organization_id": organization_id,
                    "name": f"idempotency-project-one-{first_project_id}",
                    "created_at": now,
                },
                {
                    "id": second_project_id,
                    "organization_id": organization_id,
                    "name": f"idempotency-project-two-{second_project_id}",
                    "created_at": now,
                },
            ],
        )
        connection.execute(
            text(
                "INSERT INTO resources (id, environment_id, owner_id, project_id, display_name, "
                "template_id, target_id, size_id, configuration, desired_state, status, revision, "
                "generation, installation_id, created_at, expires_at) VALUES "
                "(:id, NULL, :owner_id, :project_id, 'test resource', 'postgres', 'local', "
                "'small', '{}'::jsonb, 'running', 'pending', 1, 1, :installation_id, "
                ":created_at, :expires_at)"
            ),
            [
                {
                    "id": first_resource_id,
                    "owner_id": owner_id,
                    "project_id": first_project_id,
                    "installation_id": uuid4(),
                    "created_at": now,
                    "expires_at": now + timedelta(days=1),
                },
                {
                    "id": second_resource_id,
                    "owner_id": owner_id,
                    "project_id": second_project_id,
                    "installation_id": uuid4(),
                    "created_at": now,
                    "expires_at": now + timedelta(days=1),
                },
            ],
        )
        connection.execute(
            text(
                "INSERT INTO operations (id, resource_id, resource_generation, action, status, "
                "attempts, next_attempt_at, deadline_at, provider_outcome_uncertain, created_at) "
                "VALUES (:id, :resource_id, 1, 'provision', 'pending', 0, :now, :deadline, "
                "false, :now)"
            ),
            {
                "id": operation_id,
                "resource_id": first_resource_id,
                "now": now,
                "deadline": now + timedelta(hours=1),
            },
        )

    with pytest.raises(IntegrityError) as error:
        with postgres_engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO idempotency_records (id, user_id, project_id, route, key, "
                    "resource_id, operation_id, created_at) VALUES "
                    "(:id, :user_id, :project_id, '/api/v1/resources', 'idempotency-key', "
                    ":resource_id, :operation_id, :created_at)"
                ),
                {
                    "id": uuid4(),
                    "user_id": owner_id,
                    "project_id": second_project_id,
                    "resource_id": second_resource_id,
                    "operation_id": operation_id,
                    "created_at": now,
                },
            )

    assert error.value.orig.diag.constraint_name == "fk_idempotency_resource_operation"
