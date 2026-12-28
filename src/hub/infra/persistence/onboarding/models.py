"""Durable project onboarding progress and accepted blueprint configuration."""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Integer,
    String,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from shared.infra.persistence.base import Base, utc_now


class ProjectOnboardingRow(Base):
    __tablename__ = "project_onboardings"
    __table_args__ = (
        CheckConstraint("revision >= 0", name="revision_nonnegative"),
        CheckConstraint(
            "(source_preparation_id IS NULL AND source_commit_sha IS NULL) OR "
            "(stage <> 'draft' AND source_preparation_id IS NOT NULL AND source_commit_sha ~ "
            "'^[0-9a-f]{40}([0-9a-f]{24})?$')",
            name="source_revision_state",
        ),
        UniqueConstraint("project_id", name="uq_project_onboardings_project_id"),
        CheckConstraint(
            "(stage = 'draft' AND blueprint_id IS NULL AND blueprint_version IS NULL "
            "AND service_id IS NULL AND development_environment_id IS NULL "
            "AND production_environment_id IS NULL AND development_server_id IS NULL "
            "AND production_server_id IS NULL AND parameters IS NULL AND revision = 0 "
            "AND configuration_pull_request_number IS NULL AND configuration_branch IS NULL "
            "AND configuration_pull_request_url IS NULL "
            "AND configuration_head_commit_sha IS NULL "
            "AND production_reviewer_ids = '[]'::jsonb AND failure_code IS NULL) OR "
            "(stage IN ('blueprint_selected','configuration_publishing',"
            "'configuration_publication_failed') AND blueprint_id IS NOT NULL "
            "AND blueprint_version IS NOT NULL AND service_id IS NOT NULL "
            "AND development_environment_id IS NOT NULL AND production_environment_id IS NOT NULL "
            "AND development_server_id IS NOT NULL AND production_server_id IS NOT NULL "
            "AND parameters IS NOT NULL "
            "AND jsonb_typeof(parameters->'service_configuration_revision') = 'number' "
            "AND (parameters->>'service_configuration_revision') ~ '^[1-9][0-9]*$' "
            "AND revision >= 1 "
            "AND configuration_pull_request_number IS NULL AND configuration_branch IS NULL "
            "AND configuration_pull_request_url IS NULL "
            "AND configuration_head_commit_sha IS NULL AND production_reviewer_ids = '[]'::jsonb "
            "AND ((stage = 'configuration_publication_failed') = (failure_code IS NOT NULL))) OR "
            "(stage = 'configuration_proposed' AND blueprint_id IS NOT NULL "
            "AND blueprint_version IS NOT NULL AND service_id IS NOT NULL "
            "AND development_environment_id IS NOT NULL AND production_environment_id IS NOT NULL "
            "AND development_server_id IS NOT NULL AND production_server_id IS NOT NULL "
            "AND parameters IS NOT NULL "
            "AND jsonb_typeof(parameters->'service_configuration_revision') = 'number' "
            "AND (parameters->>'service_configuration_revision') ~ '^[1-9][0-9]*$' "
            "AND revision >= 2 "
            "AND configuration_pull_request_number > 0 AND configuration_branch IS NOT NULL "
            "AND configuration_pull_request_url IS NOT NULL "
            "AND configuration_head_commit_sha IS NOT NULL "
            "AND production_reviewer_ids = '[]'::jsonb "
            "AND failure_code IS NULL) OR "
            "(stage IN ('configuration_accepted','delivery_configuring',"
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
            "ELSE 2 END "
            "AND configuration_pull_request_number > 0 AND configuration_branch IS NOT NULL "
            "AND configuration_pull_request_url IS NOT NULL "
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
            "(stage = 'configuration_accepted' AND production_reviewer_ids = '[]'::jsonb)) "
            "AND ((stage IN ('delivery_configuration_failed','delivery_disconnection_failed')) "
            "= (failure_code IS NOT NULL)))",
            name="stage_blueprint_state",
        ),
        CheckConstraint(
            "(completed_at IS NULL AND completion_deployment_id IS NULL) OR "
            "(completed_at IS NOT NULL AND completion_deployment_id IS NOT NULL "
            "AND revision >= 5 AND stage IN "
            "('configuration_accepted','delivery_configuring','delivery_configuration_failed',"
            "'delivery_configured','delivery_disconnecting','delivery_disconnection_failed'))",
            name="completion_state",
        ),
        ForeignKeyConstraint(
            ["organization_id", "project_id"],
            ["projects.organization_id", "projects.id"],
            name="fk_onboarding_project_organization",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["project_id", "service_id"],
            ["services.project_id", "services.id"],
            name="fk_onboarding_service_project",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["project_id", "source_preparation_id"],
            ["source_preparations.project_id", "source_preparations.id"],
            name="fk_onboarding_source_preparation_project",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["project_id", "development_environment_id"],
            ["project_environments.project_id", "project_environments.id"],
            name="fk_onboarding_development_environment_project",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["project_id", "production_environment_id"],
            ["project_environments.project_id", "project_environments.id"],
            name="fk_onboarding_production_environment_project",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["project_id", "production_environment_id", "completion_deployment_id"],
            [
                "deployments.project_id",
                "deployments.project_environment_id",
                "deployments.id",
            ],
            name="fk_onboarding_completion_production_deployment",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["organization_id", "development_server_id"],
            ["customer_vps.organization_id", "customer_vps.id"],
            name="fk_onboarding_development_server_organization",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["organization_id", "production_server_id"],
            ["customer_vps.organization_id", "customer_vps.id"],
            name="fk_onboarding_production_server_organization",
            ondelete="RESTRICT",
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    project_id: Mapped[UUID] = mapped_column()
    organization_id: Mapped[UUID] = mapped_column()
    stage: Mapped[str] = mapped_column(String(32))
    revision: Mapped[int] = mapped_column(Integer)
    blueprint_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    blueprint_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    service_id: Mapped[UUID | None] = mapped_column(nullable=True)
    development_environment_id: Mapped[UUID | None] = mapped_column(nullable=True)
    production_environment_id: Mapped[UUID | None] = mapped_column(nullable=True)
    development_server_id: Mapped[UUID | None] = mapped_column(nullable=True)
    production_server_id: Mapped[UUID | None] = mapped_column(nullable=True)
    parameters: Mapped[dict[str, object] | None] = mapped_column(
        JSONB(none_as_null=True), nullable=True
    )
    production_reviewer_ids: Mapped[list[int]] = mapped_column(
        JSONB, nullable=False, default=list, server_default="[]"
    )
    failure_code: Mapped[str | None] = mapped_column(String(80), nullable=True)
    configuration_pull_request_number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    configuration_branch: Mapped[str | None] = mapped_column(String(255), nullable=True)
    configuration_pull_request_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    configuration_head_commit_sha: Mapped[str | None] = mapped_column(String(64), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completion_deployment_id: Mapped[UUID | None] = mapped_column(nullable=True)
    source_preparation_id: Mapped[UUID | None] = mapped_column(nullable=True)
    source_commit_sha: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now
    )
