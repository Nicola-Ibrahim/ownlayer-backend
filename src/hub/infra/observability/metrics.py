"""Aggregate operational metrics without credentials or resource identifiers."""

from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from shared.infra.persistence.hub.resources.models import (
    ProviderOrphanRow,
    ReservationRow,
    ResourceOperationRow,
    ResourceRow,
)


async def render_metrics(session: AsyncSession) -> str:
    now = datetime.now(UTC)
    lines = []
    for action in ("provision", "delete", "reconcile"):
        queued = await session.scalar(
            select(func.count())
            .select_from(ResourceOperationRow)
            .where(ResourceOperationRow.action == action, ResourceOperationRow.status == "pending")
        )
        oldest = await session.scalar(
            select(func.min(ResourceOperationRow.created_at)).where(
                ResourceOperationRow.action == action, ResourceOperationRow.status == "pending"
            )
        )
        age = max(0, (now - oldest).total_seconds()) if oldest else 0
        lines.extend(
            [
                f'platform_operations_queued{{kind="{action}"}} {queued or 0}',
                f'platform_operation_oldest_age_seconds{{kind="{action}"}} {age}',
            ]
        )
        for outcome in ("succeeded", "failed", "cancelled"):
            count, total = (
                await session.execute(
                    select(
                        func.count(),
                        func.coalesce(
                            func.sum(
                                func.extract(
                                    "epoch",
                                    ResourceOperationRow.completed_at
                                    - ResourceOperationRow.created_at,
                                )
                            ),
                            0,
                        ),
                    ).where(
                        ResourceOperationRow.action == action,
                        ResourceOperationRow.status == outcome,
                        ResourceOperationRow.completed_at.is_not(None),
                    )
                )
            ).one()
            labels = f'kind="{action}",outcome="{outcome}"'
            lines.extend(
                [
                    f"platform_operation_duration_seconds_sum{{{labels}}} {total}",
                    f"platform_operation_duration_seconds_count{{{labels}}} {count}",
                ]
            )
    for status, count in await session.execute(
        select(ResourceRow.status, func.count()).group_by(ResourceRow.status)
    ):
        if status in {
            "pending",
            "provisioning",
            "ready",
            "failed",
            "deleting",
            "cleanup_failed",
            "deleted",
        }:
            lines.append(f'platform_resources{{status="{status}"}} {count}')
    cleanup = await session.scalar(
        select(func.count())
        .select_from(ResourceRow)
        .where(
            ResourceRow.desired_state == "deleted",
            ResourceRow.status != "deleted",
            ResourceRow.expires_at < now,
        )
    )
    retries = await session.scalar(
        select(func.coalesce(func.sum(func.greatest(ResourceOperationRow.attempts - 1, 0)), 0))
    )
    orphans = await session.scalar(select(func.count()).select_from(ProviderOrphanRow))
    lines.extend(
        [
            f"platform_resources_overdue_cleanup_total {cleanup or 0}",
            f"platform_worker_claim_retries_total {retries or 0}",
            f"platform_orphaned_resources {orphans or 0}",
        ]
    )
    for field in ("cpu_millis", "memory_bytes", "storage_bytes"):
        reserved = await session.scalar(
            select(func.coalesce(func.sum(getattr(ReservationRow, field)), 0)).where(
                ReservationRow.released_at.is_(None)
            )
        )
        lines.append(f"platform_reserved_{field} {reserved or 0}")
    return "\n".join(lines) + "\n"
