"""Remove fingerprints represented by immutable request identity.

Revision ID: 20261226_simplify_fingerprints
Revises: 20261226_workflow_uncertain
"""

import hashlib
import json
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261226_simplify_fingerprints"
down_revision: str | Sequence[str] | None = "20261226_workflow_uncertain"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_column("build_retry_requests", "request_fingerprint")
    op.drop_constraint("request_idempotency_state", "builds", type_="check")
    op.create_check_constraint(
        "request_idempotency_state",
        "builds",
        "(requester_id IS NULL AND request_key IS NULL) OR "
        "(requester_id IS NOT NULL AND request_key IS NOT NULL)",
    )
    op.drop_column("builds", "request_fingerprint")
    op.drop_constraint("request_idempotency_state", "deployments", type_="check")
    op.create_check_constraint(
        "request_idempotency_state",
        "deployments",
        "(requester_id IS NULL AND request_kind IS NULL AND request_key IS NULL "
        "AND request_fingerprint IS NULL) OR "
        "(requester_id IS NOT NULL AND request_kind IS NOT NULL AND request_key IS NOT NULL)",
    )


def downgrade() -> None:
    connection = op.get_bind()
    non_reconstructible_deployment = connection.scalar(
        sa.text(
            "SELECT EXISTS (SELECT 1 FROM deployments "
            "WHERE request_key IS NOT NULL AND request_kind = 'preview' "
            "AND request_fingerprint IS NULL)"
        )
    )
    if non_reconstructible_deployment:
        raise RuntimeError("Preview request fingerprints cannot be reconstructed from deployments.")
    non_reconstructible = connection.scalar(
        sa.text(
            "SELECT EXISTS (SELECT 1 FROM builds "
            "WHERE request_key IS NOT NULL AND service_id IS NOT NULL)"
        )
    )
    if non_reconstructible:
        raise RuntimeError(
            "Build fingerprints for service-managed requests cannot be reconstructed."
        )

    op.add_column("builds", sa.Column("request_fingerprint", sa.String(length=64), nullable=True))
    builds = connection.execute(
        sa.text(
            "SELECT id, project_id, repository_id, source_commit_sha, dockerfile_path, "
            "build_context, architecture FROM builds WHERE request_key IS NOT NULL"
        )
    )
    for row in builds:
        payload = json.dumps(
            {
                "architecture": row.architecture,
                "build_context": row.build_context,
                "dockerfile_path": row.dockerfile_path,
                "project_id": str(row.project_id),
                "repository_id": str(row.repository_id),
                "service_id": None,
                "source_commit_sha": row.source_commit_sha,
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        connection.execute(
            sa.text("UPDATE builds SET request_fingerprint = :fingerprint WHERE id = :id"),
            {"fingerprint": hashlib.sha256(payload.encode()).hexdigest(), "id": row.id},
        )
    op.drop_constraint("request_idempotency_state", "builds", type_="check")
    op.create_check_constraint(
        "request_idempotency_state",
        "builds",
        "(requester_id IS NULL AND request_key IS NULL AND request_fingerprint IS NULL) OR "
        "(requester_id IS NOT NULL AND request_key IS NOT NULL "
        "AND request_fingerprint IS NOT NULL)",
    )

    deployments = connection.execute(
        sa.text(
            "SELECT id, project_id, build_id, project_environment_id FROM deployments "
            "WHERE request_key IS NOT NULL AND request_kind = 'persistent' "
            "AND request_fingerprint IS NULL"
        )
    )
    for row in deployments:
        payload = json.dumps(
            {
                "build_id": str(row.build_id),
                "environment_id": str(row.project_environment_id),
                "project_id": str(row.project_id),
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        connection.execute(
            sa.text("UPDATE deployments SET request_fingerprint = :fingerprint WHERE id = :id"),
            {"fingerprint": hashlib.sha256(payload.encode()).hexdigest(), "id": row.id},
        )
    op.drop_constraint("request_idempotency_state", "deployments", type_="check")
    op.create_check_constraint(
        "request_idempotency_state",
        "deployments",
        "(requester_id IS NULL AND request_kind IS NULL AND request_key IS NULL "
        "AND request_fingerprint IS NULL) OR "
        "(requester_id IS NOT NULL AND request_kind IS NOT NULL AND request_key IS NOT NULL "
        "AND request_fingerprint IS NOT NULL)",
    )

    op.add_column(
        "build_retry_requests",
        sa.Column("request_fingerprint", sa.String(length=64), nullable=True),
    )
    retries = connection.execute(
        sa.text("SELECT id, project_id, build_id FROM build_retry_requests")
    )
    for row in retries:
        payload = json.dumps(
            {"build_id": str(row.build_id), "project_id": str(row.project_id)},
            sort_keys=True,
            separators=(",", ":"),
        )
        connection.execute(
            sa.text(
                "UPDATE build_retry_requests SET request_fingerprint = :fingerprint WHERE id = :id"
            ),
            {"fingerprint": hashlib.sha256(payload.encode()).hexdigest(), "id": row.id},
        )
    op.alter_column("build_retry_requests", "request_fingerprint", nullable=False)
