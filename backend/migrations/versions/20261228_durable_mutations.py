"""Persist onboarding worker inputs and failure states.

Revision ID: 20261228_durable_mutations
Revises: 20261227_resource_request_ttl
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "20261228_durable_mutations"
down_revision: str | Sequence[str] | None = "20261227_resource_request_ttl"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "project_onboardings",
        sa.Column(
            "production_reviewer_ids",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
    )
    op.add_column(
        "project_onboardings", sa.Column("failure_code", sa.String(length=80), nullable=True)
    )
    op.drop_constraint(
        "ck_project_onboardings_completion_state", "project_onboardings", type_="check"
    )
    # Earlier releases did not persist reviewer IDs for an in-flight delivery
    # configuration. Requiring a resubmission is safer than silently configuring
    # GitHub with an empty reviewer list after the upgrade.
    op.execute(
        "UPDATE project_onboardings "
        "SET stage = 'delivery_configuration_failed', "
        "failure_code = 'legacy_reviewer_input_unavailable' "
        "WHERE stage = 'delivery_configuring'"
    )
    op.drop_constraint(
        "ck_project_onboardings_stage_blueprint_state", "project_onboardings", type_="check"
    )
    # Freeze the service revision used to render the selected blueprint. Workers
    # must not silently render a later service configuration after acceptance.
    op.execute(
        "UPDATE project_onboardings AS onboarding "
        "SET parameters = onboarding.parameters || jsonb_build_object("
        "'service_configuration_revision', service.configuration_revision) "
        "FROM services AS service "
        "WHERE onboarding.service_id = service.id AND onboarding.parameters IS NOT NULL"
    )
    op.create_check_constraint(
        "stage_blueprint_state",
        "project_onboardings",
        "(stage = 'draft' AND blueprint_id IS NULL AND blueprint_version IS NULL "
        "AND service_id IS NULL AND development_environment_id IS NULL "
        "AND production_environment_id IS NULL AND development_server_id IS NULL "
        "AND production_server_id IS NULL AND parameters IS NULL AND revision = 0 "
        "AND configuration_pull_request_number IS NULL AND configuration_branch IS NULL "
        "AND configuration_pull_request_url IS NULL AND configuration_head_commit_sha IS NULL "
        "AND failure_code IS NULL AND production_reviewer_ids = '[]'::jsonb) OR "
        "(stage IN ('blueprint_selected','configuration_publishing',"
        "'configuration_publication_failed') "
        "AND blueprint_id IS NOT NULL AND blueprint_version IS NOT NULL AND service_id IS NOT NULL "
        "AND development_environment_id IS NOT NULL AND production_environment_id IS NOT NULL "
        "AND development_server_id IS NOT NULL AND production_server_id IS NOT NULL "
        "AND parameters IS NOT NULL "
        "AND jsonb_typeof(parameters->'service_configuration_revision') = 'number' "
        "AND (parameters->>'service_configuration_revision') ~ '^[1-9][0-9]*$' "
        "AND revision >= 1 "
        "AND configuration_pull_request_number IS NULL AND configuration_branch IS NULL "
        "AND configuration_pull_request_url IS NULL AND configuration_head_commit_sha IS NULL "
        "AND production_reviewer_ids = '[]'::jsonb "
        "AND ((stage = 'configuration_publication_failed') = (failure_code IS NOT NULL))) OR "
        "(stage IN ('configuration_proposed','configuration_accepted','delivery_configuring',"
        "'delivery_configuration_failed','delivery_configured','delivery_disconnecting',"
        "'delivery_disconnection_failed') AND blueprint_id IS NOT NULL "
        "AND blueprint_version IS NOT NULL AND service_id IS NOT NULL "
        "AND development_environment_id IS NOT NULL AND production_environment_id IS NOT NULL "
        "AND development_server_id IS NOT NULL AND production_server_id IS NOT NULL "
        "AND parameters IS NOT NULL "
        "AND jsonb_typeof(parameters->'service_configuration_revision') = 'number' "
        "AND (parameters->>'service_configuration_revision') ~ '^[1-9][0-9]*$' "
        "AND revision >= "
        "CASE WHEN stage IN ('delivery_disconnecting','delivery_disconnection_failed') "
        "THEN 5 WHEN stage IN ('delivery_configuring','delivery_configuration_failed',"
        "'delivery_configured') THEN 4 WHEN stage = 'configuration_accepted' THEN 3 "
        "ELSE 2 END AND configuration_pull_request_number > 0 "
        "AND configuration_branch IS NOT NULL AND configuration_pull_request_url IS NOT NULL "
        "AND configuration_head_commit_sha IS NOT NULL "
        "AND ((stage IN ('delivery_configuring','delivery_configured',"
        "'delivery_disconnecting','delivery_disconnection_failed') "
        "AND CASE WHEN jsonb_typeof(production_reviewer_ids) = 'array' "
        "THEN jsonb_array_length(production_reviewer_ids) BETWEEN 1 AND 6 ELSE FALSE END) OR "
        "(stage = 'delivery_configuration_failed' AND "
        "((failure_code = 'legacy_reviewer_input_unavailable' "
        "AND production_reviewer_ids = '[]'::jsonb) OR "
        "(CASE WHEN jsonb_typeof(production_reviewer_ids) = 'array' "
        "THEN jsonb_array_length(production_reviewer_ids) BETWEEN 1 AND 6 ELSE FALSE END))) OR "
        "(stage IN ('configuration_proposed','configuration_accepted') "
        "AND production_reviewer_ids = '[]'::jsonb)) "
        "AND ((stage IN ('delivery_configuration_failed','delivery_disconnection_failed')) "
        "= (failure_code IS NOT NULL)))",
    )
    op.create_check_constraint(
        "completion_state",
        "project_onboardings",
        "(completed_at IS NULL AND completion_deployment_id IS NULL) OR "
        "(completed_at IS NOT NULL AND completion_deployment_id IS NOT NULL AND revision >= 5 "
        "AND stage IN ('configuration_accepted','delivery_configuring',"
        "'delivery_configuration_failed','delivery_configured','delivery_disconnecting',"
        "'delivery_disconnection_failed'))",
    )

    op.create_table(
        "private_repository_creations",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("connector_id", sa.Uuid(), nullable=False),
        sa.Column("requested_by", sa.Uuid(), nullable=False),
        sa.Column("installation_id", sa.BigInteger(), nullable=False),
        sa.Column("account_login", sa.String(length=255), nullable=False),
        sa.Column("github_user_id", sa.BigInteger(), nullable=False),
        sa.Column("github_user_login", sa.String(length=255), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("description", sa.String(length=350), nullable=True),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("provider_repository_id", sa.String(length=255), nullable=True),
        sa.Column("slug", sa.String(length=200), nullable=True),
        sa.Column("web_url", sa.String(length=500), nullable=True),
        sa.Column("default_branch", sa.String(length=255), nullable=True),
        sa.Column("error_code", sa.String(length=80), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status IN ('pending', 'succeeded', 'failed')",
            name="status_value",
        ),
        sa.CheckConstraint(
            "(status = 'succeeded' AND provider_repository_id IS NOT NULL AND slug IS NOT NULL "
            "AND web_url IS NOT NULL AND default_branch IS NOT NULL AND error_code IS NULL) OR "
            "(status = 'pending' AND provider_repository_id IS NULL AND slug IS NULL "
            "AND web_url IS NULL AND default_branch IS NULL AND error_code IS NULL) OR "
            "(status = 'failed' AND provider_repository_id IS NULL AND slug IS NULL "
            "AND web_url IS NULL AND default_branch IS NULL AND error_code IS NOT NULL)",
            name="result_state",
        ),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["requested_by"], ["users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(
            ["project_id", "connector_id"],
            ["platform_connectors.project_id", "platform_connectors.id"],
            ondelete="CASCADE",
            name="fk_private_repository_creation_connector_project",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "uq_private_repository_creation_pending_name",
        "private_repository_creations",
        ["project_id", "connector_id", "name"],
        unique=True,
        postgresql_where=sa.text("status = 'pending'"),
    )

    op.create_table(
        "source_imports",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("connector_id", sa.Uuid(), nullable=False),
        sa.Column("requested_by", sa.Uuid(), nullable=False),
        sa.Column("installation_id", sa.BigInteger(), nullable=False),
        sa.Column("account_login", sa.String(length=255), nullable=False),
        sa.Column("github_user_id", sa.BigInteger(), nullable=False),
        sa.Column("github_user_login", sa.String(length=255), nullable=False),
        sa.Column("archive_sha256", sa.String(length=64), nullable=False),
        sa.Column("archive_size_bytes", sa.Integer(), nullable=False),
        sa.Column("repository_name", sa.String(length=100), nullable=False),
        sa.Column("description", sa.String(length=200), nullable=True),
        sa.Column("exclude_paths", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column(
            "approved_warning_paths", postgresql.JSONB(astext_type=sa.Text()), nullable=False
        ),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("repository_id", sa.Uuid(), nullable=True),
        sa.Column("provider_repository_id", sa.String(length=255), nullable=True),
        sa.Column("slug", sa.String(length=200), nullable=True),
        sa.Column("web_url", sa.String(length=500), nullable=True),
        sa.Column("default_branch", sa.String(length=255), nullable=True),
        sa.Column("error_code", sa.String(length=80), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("status IN ('pending', 'succeeded', 'failed')", name="status_value"),
        sa.CheckConstraint("archive_size_bytes BETWEEN 1 AND 50000000", name="archive_size"),
        sa.CheckConstraint(
            "(status = 'succeeded' AND repository_id IS NOT NULL "
            "AND provider_repository_id IS NOT NULL AND slug IS NOT NULL AND web_url IS NOT NULL "
            "AND default_branch IS NOT NULL AND error_code IS NULL) OR "
            "(status = 'pending' AND repository_id IS NULL AND provider_repository_id IS NULL "
            "AND slug IS NULL AND web_url IS NULL AND default_branch IS NULL "
            "AND error_code IS NULL) OR "
            "(status = 'failed' AND repository_id IS NULL AND provider_repository_id IS NULL "
            "AND slug IS NULL AND web_url IS NULL AND default_branch IS NULL "
            "AND error_code IS NOT NULL)",
            name="result_state",
        ),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["requested_by"], ["users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(
            ["project_id", "connector_id"],
            ["platform_connectors.project_id", "platform_connectors.id"],
            ondelete="CASCADE",
            name="fk_source_import_connector_project",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("project_id", "id", name="uq_source_import_project_id"),
    )
    op.create_index(
        "ix_source_imports_project_created", "source_imports", ["project_id", "created_at"]
    )
    op.create_table(
        "source_import_archives",
        sa.Column("import_id", sa.Uuid(), nullable=False),
        sa.Column("content", sa.LargeBinary(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["import_id"], ["source_imports.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("import_id"),
    )


def downgrade() -> None:
    op.execute(
        "DELETE FROM outbox_messages WHERE topic IN "
        "('developers_hub.hosting.publish_configuration',"
        "'developers_hub.hosting.configure_delivery',"
        "'developers_hub.hosting.disconnect_delivery',"
        "'developers_hub.source_control.create_private_repository',"
        "'developers_hub.source_control.publish_source_import')"
    )
    op.drop_table("source_import_archives")
    op.drop_index("ix_source_imports_project_created", table_name="source_imports")
    op.drop_table("source_imports")
    op.drop_index(
        "uq_private_repository_creation_pending_name", table_name="private_repository_creations"
    )
    op.drop_table("private_repository_creations")
    op.drop_constraint("completion_state", "project_onboardings", type_="check")
    op.drop_constraint("stage_blueprint_state", "project_onboardings", type_="check")
    op.execute(
        "UPDATE project_onboardings SET stage = 'delivery_configuring', failure_code = NULL "
        "WHERE stage = 'delivery_configuration_failed' "
        "AND failure_code = 'legacy_reviewer_input_unavailable'"
    )
    op.execute(
        "UPDATE project_onboardings SET stage = 'blueprint_selected', failure_code = NULL "
        "WHERE stage IN ('configuration_publishing','configuration_publication_failed')"
    )
    op.execute(
        "UPDATE project_onboardings SET stage = 'configuration_accepted', failure_code = NULL "
        "WHERE stage = 'delivery_configuration_failed'"
    )
    op.execute(
        "UPDATE project_onboardings SET stage = 'delivery_configured', failure_code = NULL "
        "WHERE stage = 'delivery_disconnection_failed'"
    )
    op.execute(
        "UPDATE project_onboardings SET parameters = parameters - 'service_configuration_revision' "
        "WHERE parameters IS NOT NULL"
    )
    op.create_check_constraint(
        "stage_blueprint_state",
        "project_onboardings",
        "(stage = 'draft' AND blueprint_id IS NULL AND blueprint_version IS NULL "
        "AND service_id IS NULL AND development_environment_id IS NULL "
        "AND production_environment_id IS NULL AND development_server_id IS NULL "
        "AND production_server_id IS NULL AND parameters IS NULL AND revision = 0 "
        "AND configuration_pull_request_number IS NULL AND configuration_branch IS NULL "
        "AND configuration_pull_request_url IS NULL AND configuration_head_commit_sha IS NULL) OR "
        "(stage = 'blueprint_selected' AND blueprint_id IS NOT NULL "
        "AND blueprint_version IS NOT NULL AND service_id IS NOT NULL "
        "AND development_environment_id IS NOT NULL AND production_environment_id IS NOT NULL "
        "AND development_server_id IS NOT NULL AND production_server_id IS NOT NULL "
        "AND parameters IS NOT NULL AND revision >= 1 "
        "AND configuration_pull_request_number IS NULL AND configuration_branch IS NULL "
        "AND configuration_pull_request_url IS NULL AND configuration_head_commit_sha IS NULL) OR "
        "(stage = 'configuration_proposed' AND blueprint_id IS NOT NULL "
        "AND blueprint_version IS NOT NULL AND service_id IS NOT NULL "
        "AND development_environment_id IS NOT NULL AND production_environment_id IS NOT NULL "
        "AND development_server_id IS NOT NULL AND production_server_id IS NOT NULL "
        "AND parameters IS NOT NULL AND revision >= 2 "
        "AND configuration_pull_request_number > 0 AND configuration_branch IS NOT NULL "
        "AND configuration_pull_request_url IS NOT NULL "
        "AND configuration_head_commit_sha IS NOT NULL) OR "
        "(stage = 'configuration_accepted' AND blueprint_id IS NOT NULL "
        "AND blueprint_version IS NOT NULL AND service_id IS NOT NULL "
        "AND development_environment_id IS NOT NULL AND production_environment_id IS NOT NULL "
        "AND development_server_id IS NOT NULL AND production_server_id IS NOT NULL "
        "AND parameters IS NOT NULL AND revision >= 3 "
        "AND configuration_pull_request_number > 0 AND configuration_branch IS NOT NULL "
        "AND configuration_pull_request_url IS NOT NULL "
        "AND configuration_head_commit_sha IS NOT NULL) OR "
        "(stage = 'delivery_configuring' AND blueprint_id IS NOT NULL "
        "AND blueprint_version IS NOT NULL AND service_id IS NOT NULL "
        "AND development_environment_id IS NOT NULL AND production_environment_id IS NOT NULL "
        "AND development_server_id IS NOT NULL AND production_server_id IS NOT NULL "
        "AND parameters IS NOT NULL AND revision >= 4 "
        "AND configuration_pull_request_number > 0 AND configuration_branch IS NOT NULL "
        "AND configuration_pull_request_url IS NOT NULL "
        "AND configuration_head_commit_sha IS NOT NULL) OR "
        "(stage = 'delivery_configured' AND blueprint_id IS NOT NULL "
        "AND blueprint_version IS NOT NULL AND service_id IS NOT NULL "
        "AND development_environment_id IS NOT NULL AND production_environment_id IS NOT NULL "
        "AND development_server_id IS NOT NULL AND production_server_id IS NOT NULL "
        "AND parameters IS NOT NULL AND revision >= 4 "
        "AND configuration_pull_request_number > 0 AND configuration_branch IS NOT NULL "
        "AND configuration_pull_request_url IS NOT NULL "
        "AND configuration_head_commit_sha IS NOT NULL) OR "
        "(stage = 'delivery_disconnecting' AND blueprint_id IS NOT NULL "
        "AND blueprint_version IS NOT NULL AND service_id IS NOT NULL "
        "AND development_environment_id IS NOT NULL AND production_environment_id IS NOT NULL "
        "AND development_server_id IS NOT NULL AND production_server_id IS NOT NULL "
        "AND parameters IS NOT NULL AND revision >= 5 "
        "AND configuration_pull_request_number > 0 AND configuration_branch IS NOT NULL "
        "AND configuration_pull_request_url IS NOT NULL "
        "AND configuration_head_commit_sha IS NOT NULL)",
    )
    op.drop_column("project_onboardings", "failure_code")
    op.drop_column("project_onboardings", "production_reviewer_ids")
